"""Schedule Workbench notebooks to run on Cloud Run jobs.

Each scheduled notebook becomes:
  * a copy of the notebook in GCS   (gs://<bucket>/notebooks/<owner>/<file>.ipynb)
  * a Cloud Run job named nb-<owner>-<notebook>, running the team image's
    /usr/local/bin/run-notebook as the notebook-runner service account
  * optionally a Cloud Scheduler job <job>-schedule that starts it on a cron schedule

Executed notebooks are written to gs://<bucket>/notebook-runs/<job>/<YYYY>/<MM>/<DD>/.

Use from a notebook:
    import nb_scheduler
    nb_scheduler.show()          # the form

or from code:
    nb_scheduler.schedule_notebook("reports/daily.ipynb", "0 6 * * *", params={"region": "TT"})
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import google.auth
import requests
from google.auth.transport.requests import AuthorizedSession

# ---------------------------------------------------------------------------------
# Team settings, worked out per project when first needed:
#   1. NB_SCHEDULER_<SETTING> environment variables, if set
#   2. project metadata written by admin-setup.sh (keys nb-scheduler-*)
#   3. defaults derived from the project: bucket <project>-notebooks,
#      runner notebook-runner@<project>.iam.gserviceaccount.com
# Change for one session with nb_scheduler.configure(...).
# ---------------------------------------------------------------------------------
DEFAULT_IMAGE = "us-central1-docker.pkg.dev/global-utils-478717/ghldocker/workbench-08-12-2026:v2"

# setting name -> project metadata key (and NB_SCHEDULER_<NAME> environment variable)
PROJECT_KEYS = {
    "project": "nb-scheduler-project",
    "region": "nb-scheduler-region",
    "bucket": "nb-scheduler-bucket",
    "image": "nb-scheduler-image",
    "runner_service_account": "nb-scheduler-runner-sa",
    "time_zone": "nb-scheduler-time-zone",
}


@dataclass
class Settings:
    project: str = ""
    region: str = "us-central1"
    image: str = DEFAULT_IMAGE
    runner_service_account: str = ""
    bucket: str = ""
    time_zone: str = "America/Port_of_Spain"
    job_prefix: str = "nb-"
    default_timeout_hours: float = 2
    machine_sizes: dict = field(default_factory=lambda: {
        "Small (1 CPU, 2 GB)": ("1", "2Gi"),
        "Medium (2 CPU, 4 GB)": ("2", "4Gi"),
        "Large (4 CPU, 16 GB)": ("4", "16Gi"),
    })


def _setting_from_project(name):
    return os.environ.get(f"NB_SCHEDULER_{name.upper()}") or _metadata(f"project/attributes/{PROJECT_KEYS[name]}")


def load_settings(project=None):
    """Work out the team settings for this instance's project."""
    s = Settings()
    s.project = project or _setting_from_project("project") or _metadata("project/project-id")
    if not s.project:
        try:
            s.project = google.auth.default()[1] or ""
        except Exception:  # noqa: BLE001
            pass
    if not s.project:
        raise RuntimeError("Couldn't work out the Google Cloud project. Run "
                           "nb_scheduler.configure(project='your-project-id').")
    for name in PROJECT_KEYS:
        if name != "project":
            value = _setting_from_project(name)
            if value:
                setattr(s, name, value)
    s.bucket = s.bucket or f"{s.project}-notebooks"
    s.runner_service_account = s.runner_service_account or f"notebook-runner@{s.project}.iam.gserviceaccount.com"
    return s


class _LazySettings:
    """Loads the settings the first time one is used, so importing never makes network calls."""
    def __init__(self):
        object.__setattr__(self, "_s", None)

    def _get(self):
        if self._s is None:
            object.__setattr__(self, "_s", load_settings())
        return self._s

    def __getattr__(self, name):
        return getattr(self._get(), name)

    def __setattr__(self, name, value):
        setattr(self._get(), name, value)

    def reload(self, project=None):
        object.__setattr__(self, "_s", load_settings(project))
        return self._s

    def __repr__(self):
        return repr(self._get())


SETTINGS = _LazySettings()
MANAGED_LABEL = ("managed-by", "nb-scheduler")


def configure(**changes):
    """Override settings for this session, e.g. configure(bucket="other-bucket").
    configure(project="x") reloads everything for project x first."""
    if "project" in changes:
        SETTINGS.reload(changes.pop("project"))
    for key, value in changes.items():
        if not hasattr(Settings, key) and key not in Settings.__dataclass_fields__:
            raise AttributeError(f"Unknown setting '{key}'")
        setattr(SETTINGS, key, value)
    return SETTINGS


# ---------------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------------
_SESSION = None


def _session():
    global _SESSION
    if _SESSION is None:
        creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        _SESSION = AuthorizedSession(creds)
    return _SESSION


class ApiError(RuntimeError):
    pass


def _api(method, url, body=None, params=None, ok404=False):
    """Call a Google REST API; return the JSON response (or None for 404 if ok404)."""
    r = _session().request(method, url, json=body, params=params, timeout=60)
    if r.status_code == 404 and ok404:
        return None
    if r.status_code >= 400:
        try:
            msg = r.json().get("error", {}).get("message", r.text)
        except ValueError:
            msg = r.text
        if r.status_code == 403:
            msg += (f"\n\nThis instance calls Google as {runtime_identity()}. Ask your admin to add it to "
                    "TEAM_MEMBERS in admin-setup.sh and run the script.")
        raise ApiError(f"{method} {url.split('googleapis.com')[-1]} failed ({r.status_code}): {msg}")
    return r.json() if r.content else {}


def _run_url(path=""):
    return f"https://run.googleapis.com/v2/projects/{SETTINGS.project}/locations/{SETTINGS.region}/jobs{path}"


def _sched_url(path=""):
    return (f"https://cloudscheduler.googleapis.com/v1/projects/{SETTINGS.project}"
            f"/locations/{SETTINGS.region}/jobs{path}")


def _slug(text, max_len):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:max_len].strip("-")


USER_FILE = Path.home() / ".config" / "nb_scheduler" / "user"


def _metadata(path):
    try:
        r = requests.get(f"http://metadata.google.internal/computeMetadata/v1/{path}",
                         headers={"Metadata-Flavor": "Google"}, timeout=2)
        return r.text.strip() if r.ok else ""
    except requests.RequestException:
        return ""


def runtime_identity():
    """The account this instance calls Google APIs as (usually a service account)."""
    email = _metadata("instance/service-accounts/default/email")
    if "@" in email:
        return email
    try:
        out = subprocess.run(["gcloud", "config", "get-value", "account"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        if "@" in out:
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def _is_person(email):
    return bool(email) and "@" in email and not email.endswith("gserviceaccount.com")


def current_user():
    """Email of the person using this instance, or "" if it can't be told.

    Uses the instance's single-user setting if it has one, otherwise the email saved
    with set_user() (the form asks for it once)."""
    owner = _metadata("instance/attributes/proxy-user-mail")
    if _is_person(owner):
        return owner
    try:
        saved = USER_FILE.read_text().strip()
        if _is_person(saved):
            return saved
    except OSError:
        pass
    return ""


def set_user(email):
    """Remember your work email on this instance (used to name and group your schedules)."""
    email = (email or "").strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", email) or not _is_person(email):
        raise ValueError("Enter your own work email, e.g. firstname.lastname@myguardiangroup.com")
    USER_FILE.parent.mkdir(parents=True, exist_ok=True)
    USER_FILE.write_text(email)
    return email


def _resolve_owner(owner_email):
    owner = owner_email or current_user()
    if not _is_person(owner):
        raise ValueError("I couldn't tell who you are on this instance. Enter your work email in the form, "
                         "or run nb_scheduler.set_user('you@myguardiangroup.com').")
    return owner


def _owner_label(email):
    return _slug(email.replace("@", "_at_"), 63) or "unknown"


def job_name_for(notebook_path, owner_email):
    """nb-<owner>-<notebook>, lowercase, at most 49 characters."""
    owner = _slug(owner_email.split("@")[0], 12) or "user"
    nb = _slug(Path(notebook_path).stem, 49 - len(SETTINGS.job_prefix) - len(owner) - 1) or "notebook"
    return f"{SETTINGS.job_prefix}{owner}-{nb}"


def _check_managed(job_name):
    if not job_name.startswith(SETTINGS.job_prefix):
        raise ValueError(f"'{job_name}' isn't a notebook schedule (names start with {SETTINGS.job_prefix})")


def _wait_operation(op, what, timeout_s=300):
    """Wait for a Cloud Run long-running operation."""
    deadline = time.time() + timeout_s
    while not op.get("done"):
        if time.time() > deadline:
            raise ApiError(f"Timed out waiting for {what}")
        time.sleep(2)
        op = _api("GET", f"https://run.googleapis.com/v2/{op['name']}")
    if "error" in op:
        raise ApiError(f"{what} failed: {op['error'].get('message', op['error'])}")
    return op.get("response", {})


# ---------------------------------------------------------------------------------
# Schedules: plain-English description and builder
# ---------------------------------------------------------------------------------
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def build_cron(frequency, hour=6, minute=0, weekday="Monday", day_of_month=1, custom=""):
    """Turn a friendly choice into a cron expression."""
    if not (0 <= int(hour) <= 23 and 0 <= int(minute) <= 59):
        raise ValueError("Time must be between 00:00 and 23:59")
    h, m = int(hour), int(minute)
    if frequency == "Every day":
        return f"{m} {h} * * *"
    if frequency == "Weekdays (Mon-Fri)":
        return f"{m} {h} * * 1-5"
    if frequency == "Every week":
        return f"{m} {h} * * {(WEEKDAYS.index(weekday) + 1) % 7}"
    if frequency == "Every month":
        if not 1 <= int(day_of_month) <= 28:
            raise ValueError("Day of month must be 1-28 (so it runs in every month)")
        return f"{m} {h} {int(day_of_month)} * *"
    if frequency == "Every hour":
        return f"{m} * * * *"
    if frequency == "Custom (cron)":
        if len(custom.split()) != 5:
            raise ValueError("A cron schedule has 5 parts, e.g. '0 6 * * 1-5'")
        return custom.strip()
    raise ValueError(f"Unknown frequency '{frequency}'")


def describe_cron(cron):
    try:
        from cron_descriptor import get_description
        return get_description(cron)
    except Exception:  # noqa: BLE001 - description is cosmetic
        return cron


def _params_to_string(params):
    if not params:
        return ""
    if isinstance(params, str):
        params = dict(line.split("=", 1) for line in params.replace(",", "\n").splitlines() if line.strip())
    bad = [k for k, v in params.items() if "," in str(v) or "," in str(k) or not str(k).strip()]
    if bad:
        raise ValueError(f"Parameter names and values can't contain commas: {bad}")
    return ",".join(f"{str(k).strip()}={str(v).strip()}" for k, v in params.items())


# ---------------------------------------------------------------------------------
# Main actions
# ---------------------------------------------------------------------------------
def upload_notebook(local_path, owner_email):
    """Copy the notebook (as currently saved) to GCS and return its gs:// path."""
    from google.cloud import storage
    path = Path(local_path).expanduser()
    if not path.is_file() or path.suffix != ".ipynb":
        raise FileNotFoundError(f"Not a notebook file: {path}")
    blob_name = f"notebooks/{_owner_label(owner_email)}/{path.name}"
    try:
        storage.Client(project=SETTINGS.project).bucket(SETTINGS.bucket).blob(blob_name).upload_from_filename(str(path))
    except Exception as e:  # noqa: BLE001 - turn permission errors into a clear message
        if "403" in str(e) or "storage.objects.create" in str(e):
            raise PermissionError(
                f"{runtime_identity()} can't save notebooks to gs://{SETTINGS.bucket}. Ask your admin to add "
                "it to TEAM_MEMBERS in admin-setup.sh and run the script.") from None
        raise
    return f"gs://{SETTINGS.bucket}/{blob_name}"


def save_job(job_name, notebook_gcs, owner_email, params="", machine_size=None, timeout_hours=None):
    """Create or update the Cloud Run job for a notebook."""
    _check_managed(job_name)
    cpu, memory = SETTINGS.machine_sizes[machine_size or "Medium (2 CPU, 4 GB)"]
    timeout_s = int(float(timeout_hours or SETTINGS.default_timeout_hours) * 3600)
    if not 60 <= timeout_s <= 168 * 3600:
        raise ValueError("Time limit must be between 1 minute and 168 hours")
    env = [{"name": "NOTEBOOK", "value": notebook_gcs},
           {"name": "OUTPUT_PREFIX", "value": f"gs://{SETTINGS.bucket}/notebook-runs"}]
    param_str = _params_to_string(params)
    if param_str:
        env.append({"name": "PARAMS", "value": param_str})
    job = {
        "labels": {MANAGED_LABEL[0]: MANAGED_LABEL[1], "created-by": _owner_label(owner_email)},
        "template": {
            "taskCount": 1,
            "template": {
                "containers": [{
                    "image": SETTINGS.image,
                    "command": ["/usr/local/bin/run-notebook"],
                    "env": env,
                    "resources": {"limits": {"cpu": cpu, "memory": memory}},
                }],
                "timeout": f"{timeout_s}s",
                "maxRetries": 0,
                "serviceAccount": SETTINGS.runner_service_account,
            },
        },
    }
    op = _api("PATCH", _run_url(f"/{job_name}"), body=job, params={"allowMissing": "true"})
    _wait_operation(op, f"saving job {job_name}")
    return job_name


def set_schedule(job_name, cron, time_zone=None, description=""):
    """Create or update the Cloud Scheduler trigger for a job."""
    _check_managed(job_name)
    sched_id = f"{job_name}-schedule"
    body = {
        "name": f"projects/{SETTINGS.project}/locations/{SETTINGS.region}/jobs/{sched_id}",
        "description": description[:500],
        "schedule": cron,
        "timeZone": time_zone or SETTINGS.time_zone,
        "httpTarget": {
            "uri": _run_url(f"/{job_name}:run"),
            "httpMethod": "POST",
            "oauthToken": {"serviceAccountEmail": SETTINGS.runner_service_account},
        },
    }
    if _api("GET", _sched_url(f"/{sched_id}"), ok404=True) is None:
        return _api("POST", _sched_url(), body=body)
    return _api("PATCH", _sched_url(f"/{sched_id}"), body=body,
                params={"updateMask": "description,schedule,timeZone,httpTarget"})


def schedule_notebook(notebook_path, cron, params="", machine_size=None, timeout_hours=None,
                      time_zone=None, owner_email=None):
    """Upload the notebook, create/update its job, and schedule it. Returns a summary dict."""
    owner = _resolve_owner(owner_email)
    job_name = job_name_for(notebook_path, owner)
    gcs = upload_notebook(notebook_path, owner)
    save_job(job_name, gcs, owner, params, machine_size, timeout_hours)
    set_schedule(job_name, cron, time_zone,
                 description=f"{Path(notebook_path).name} | owner {owner} | {describe_cron(cron)}")
    return {"job": job_name, "notebook": gcs, "schedule": cron, "when": describe_cron(cron), "owner": owner}


def run_notebook_now(notebook_path, params="", machine_size=None, timeout_hours=None, owner_email=None):
    """Upload the notebook, create/update its job (no schedule) and start one run now."""
    owner = _resolve_owner(owner_email)
    job_name = job_name_for(notebook_path, owner)
    gcs = upload_notebook(notebook_path, owner)
    save_job(job_name, gcs, owner, params, machine_size, timeout_hours)
    run_now(job_name)
    return {"job": job_name, "notebook": gcs, "owner": owner}


def run_now(job_name):
    _check_managed(job_name)
    return _api("POST", _run_url(f"/{job_name}:run"), body={})


def pause(job_name):
    _check_managed(job_name)
    return _api("POST", _sched_url(f"/{job_name}-schedule:pause"))


def resume(job_name):
    _check_managed(job_name)
    return _api("POST", _sched_url(f"/{job_name}-schedule:resume"))


def delete(job_name):
    """Delete the schedule and the job. Past outputs in GCS are kept."""
    _check_managed(job_name)
    _api("DELETE", _sched_url(f"/{job_name}-schedule"), ok404=True)
    op = _api("DELETE", _run_url(f"/{job_name}"), ok404=True)
    if op:
        _wait_operation(op, f"deleting job {job_name}")


# ---------------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------------
_STATUS = {"EXECUTION_SUCCEEDED": "Succeeded", "EXECUTION_FAILED": "Failed",
           "EXECUTION_RUNNING": "Running", "EXECUTION_PENDING": "Starting",
           "EXECUTION_CANCELLED": "Cancelled"}


def _paged(url, key):
    items, token = [], None
    while True:
        page = _api("GET", url, params={"pageSize": 200, **({"pageToken": token} if token else {})})
        items += page.get(key, [])
        token = page.get("nextPageToken")
        if not token:
            return items


def _fmt_time(ts):
    if not ts:
        return ""
    t = _dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    try:
        from zoneinfo import ZoneInfo
        t = t.astimezone(ZoneInfo(SETTINGS.time_zone))
    except Exception:  # noqa: BLE001
        pass
    return t.strftime("%Y-%m-%d %H:%M")


def latest_output(job_name):
    """gs:// path and browser link of the newest executed notebook for a job, if any."""
    from google.cloud import storage
    blobs = list(storage.Client(project=SETTINGS.project).list_blobs(
        SETTINGS.bucket, prefix=f"notebook-runs/{job_name}/"))
    if not blobs:
        return None, None
    newest = max(blobs, key=lambda b: b.updated)
    return (f"gs://{SETTINGS.bucket}/{newest.name}",
            f"https://storage.cloud.google.com/{SETTINGS.bucket}/{newest.name}")


def list_schedules(owner_email=None, with_outputs=True):
    """Notebook jobs (all, or one owner's) with schedule, state and last run."""
    scheds = {s["name"].split("/")[-1]: s for s in _paged(_sched_url(), "jobs")}
    rows = []
    for job in _paged(_run_url(), "jobs"):
        labels = job.get("labels", {})
        if labels.get(MANAGED_LABEL[0]) != MANAGED_LABEL[1]:
            continue
        if owner_email and labels.get("created-by") != _owner_label(owner_email):
            continue
        name = job["name"].split("/")[-1]
        env = {e["name"]: e.get("value", "") for e in
               job.get("template", {}).get("template", {}).get("containers", [{}])[0].get("env", [])}
        sched = scheds.get(f"{name}-schedule")
        last = job.get("latestCreatedExecution", {})
        row = {
            "job": name,
            "notebook": env.get("NOTEBOOK", "").split("/")[-1],
            "owner": labels.get("created-by", ""),
            "schedule": describe_cron(sched["schedule"]) if sched else "Not scheduled",
            "state": {"ENABLED": "Active", "PAUSED": "Paused"}.get(sched.get("state"), sched.get("state", ""))
                     if sched else "-",
            "next_run": _fmt_time(sched.get("scheduleTime")) if sched and sched.get("state") == "ENABLED" else "",
            "last_run": _fmt_time(last.get("createTime")),
            "last_status": _STATUS.get(last.get("completionStatus"), "Never run" if not last else ""),
            "params": env.get("PARAMS", ""),
            "output": None, "output_link": None,
        }
        if with_outputs:
            row["output"], row["output_link"] = latest_output(name)
        rows.append(row)
    return sorted(rows, key=lambda r: (r["owner"], r["notebook"]))


def show():
    """Display the scheduling form (see nb_scheduler_ui)."""
    from nb_scheduler_ui import SchedulerUI
    return SchedulerUI().show()
