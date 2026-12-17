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

How the pieces fit together
---------------------------
    notebook (.ipynb on the instance)
        │  upload_notebook()            copies the saved file to GCS
        ▼
    gs://<bucket>/notebooks/<owner>/<file>.ipynb
        │  save_job()                   Cloud Run job pointing at that copy
        ▼
    Cloud Run job  nb-<owner>-<notebook>
        ▲  set_schedule()               Cloud Scheduler POSTs to the job's :run endpoint
        │
    Cloud Scheduler job  nb-<owner>-<notebook>-schedule

The Cloud Run job is the unit everything else hangs off: the schedule is named after it,
outputs are filed under its name, and pause/resume/delete all take the job name.
"""
from __future__ import annotations

__version__ = "0.1.0"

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

try:  # Python 3.9+; without it times are shown in UTC
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


# =================================================================================
# Settings
# =================================================================================
# Team settings are worked out per project the first time one is needed:
#   1. NB_SCHEDULER_<SETTING> environment variables, if set
#   2. project metadata written by admin-setup.sh (keys nb-scheduler-*)
#   3. defaults derived from the project: bucket <project>-notebooks,
#      runner notebook-runner@<project>.iam.gserviceaccount.com
# Change them for one session with nb_scheduler.configure(...).
# ---------------------------------------------------------------------------------
DEFAULT_IMAGE = "us-central1-docker.pkg.dev/global-utils-478717/ghldocker/workbench-08-12-2026:v2"
DEFAULT_MACHINE_SIZE = "Medium (2 CPU, 4 GB)"

# Setting name -> project metadata key. The matching environment variable is
# NB_SCHEDULER_<NAME>, e.g. NB_SCHEDULER_BUCKET.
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
    region: str = "us-central1"            # where both the Cloud Run and Cloud Scheduler jobs live
    image: str = DEFAULT_IMAGE             # must contain /usr/local/bin/run-notebook
    runner_service_account: str = ""       # identity the notebook runs as (and Scheduler calls Run as)
    bucket: str = ""                       # holds notebook copies and executed outputs
    time_zone: str = "America/Port_of_Spain"   # for cron schedules and for displaying times
    job_prefix: str = "nb-"                # marks jobs this module is allowed to touch
    default_timeout_hours: float = 2
    # Label shown in the form -> (Cloud Run CPU limit, memory limit)
    machine_sizes: dict = field(default_factory=lambda: {
        "Small (1 CPU, 2 GB)": ("1", "2Gi"),
        "Medium (2 CPU, 4 GB)": ("2", "4Gi"),
        "Large (4 CPU, 16 GB)": ("4", "16Gi"),
    })


def _metadata(path):
    """Read a value from the GCE metadata server, or "" when not on Google Cloud / not set.

    The short timeout keeps things quick on a laptop, where metadata.google.internal
    doesn't resolve."""
    try:
        r = requests.get(f"http://metadata.google.internal/computeMetadata/v1/{path}",
                         headers={"Metadata-Flavor": "Google"}, timeout=2)
        return r.text.strip() if r.ok else ""
    except requests.RequestException:
        return ""


def _env_setting(name):
    return os.environ.get(f"NB_SCHEDULER_{name.upper()}", "")


def _metadata_setting(name):
    return _metadata(f"project/attributes/{PROJECT_KEYS[name]}")


def load_settings(project=None):
    """Work out the team settings for a project (by default, this instance's project)."""
    s = Settings()
    instance_project = _metadata("project/project-id")

    # Which project? Explicit argument, then env var / metadata override, then the
    # instance's own project, then whatever gcloud / application-default credentials say.
    s.project = project or _env_setting("project") or _metadata_setting("project") or instance_project
    if not s.project:
        try:
            s.project = google.auth.default()[1] or ""
        except Exception:  # noqa: BLE001 - no credentials at all; handled just below
            pass
    if not s.project:
        raise RuntimeError("Couldn't work out the Google Cloud project. Run "
                           "nb_scheduler.configure(project='your-project-id').")

    # The metadata server only knows about the project this instance lives in, so its
    # nb-scheduler-* keys are only meaningful when we're targeting that same project.
    # (Otherwise configure(project="other") would pick up *this* project's bucket.)
    use_metadata = (s.project == instance_project)
    for name in PROJECT_KEYS:
        if name == "project":
            continue
        value = _env_setting(name) or (_metadata_setting(name) if use_metadata else "")
        if value:
            setattr(s, name, value)

    # Derived defaults for anything still unset.
    s.bucket = s.bucket or f"{s.project}-notebooks"
    s.runner_service_account = (s.runner_service_account
                                or f"notebook-runner@{s.project}.iam.gserviceaccount.com")
    return s


class _LazySettings:
    """A stand-in for a Settings object that loads it the first time any setting is read.

    This keeps `import nb_scheduler` free of network calls (load_settings() talks to the
    metadata server). Attribute reads and writes are passed straight through to the real
    Settings object once it exists."""

    def __init__(self):
        # object.__setattr__ bypasses our own __setattr__, which would trigger a load.
        object.__setattr__(self, "_s", None)

    def _get(self):
        if self._s is None:
            object.__setattr__(self, "_s", load_settings())
        return self._s

    def __getattr__(self, name):
        # Only called for names not found on _LazySettings itself (i.e. the settings).
        return getattr(self._get(), name)

    def __setattr__(self, name, value):
        setattr(self._get(), name, value)

    def reload(self, project=None):
        object.__setattr__(self, "_s", load_settings(project))
        return self._s

    def __repr__(self):
        return repr(self._get())


SETTINGS = _LazySettings()

# Every Cloud Run job this module creates carries this label. Listing filters on it, so
# other Cloud Run jobs in the project are never shown or touched.
MANAGED_LABEL = ("managed-by", "nb-scheduler")


def configure(**changes):
    """Override settings for this session, e.g. configure(bucket="other-bucket").

    configure(project="x") first reloads everything for project x, then applies the
    other changes on top."""
    if "project" in changes:
        SETTINGS.reload(changes.pop("project"))
    for key, value in changes.items():
        if key not in Settings.__dataclass_fields__:
            raise AttributeError(f"Unknown setting '{key}'. "
                                 f"Known settings: {', '.join(Settings.__dataclass_fields__)}")
        setattr(SETTINGS, key, value)
    return SETTINGS


# =================================================================================
# Low-level helpers: REST calls, naming, identity
# =================================================================================
_SESSION = None


def _session():
    """One authorised HTTP session, created on first use and reused afterwards."""
    global _SESSION
    if _SESSION is None:
        creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        _SESSION = AuthorizedSession(creds)
    return _SESSION


class ApiError(RuntimeError):
    """A Google API call failed; the message includes the API's own explanation."""


def _api(method, url, body=None, params=None, ok404=False):
    """Call a Google REST API and return the JSON response.

    With ok404=True a 404 returns None instead of raising (used for "does it exist?"
    checks and for deletes that should be idempotent)."""
    r = _session().request(method, url, json=body, params=params, timeout=60)
    if r.status_code == 404 and ok404:
        return None
    if r.status_code >= 400:
        try:
            msg = r.json().get("error", {}).get("message", r.text)
        except ValueError:
            msg = r.text
        if r.status_code == 403:
            # Almost always a missing IAM grant for this instance's service account.
            msg += (f"\n\nThis instance calls Google as {runtime_identity()}. Ask your admin to add it to "
                    "TEAM_MEMBERS in admin-setup.sh and run the script.")
        raise ApiError(f"{method} {url.split('googleapis.com')[-1]} failed ({r.status_code}): {msg}")
    return r.json() if r.content else {}


def _run_url(path=""):
    """Cloud Run Admin API v2 URL for jobs in the configured project and region."""
    return f"https://run.googleapis.com/v2/projects/{SETTINGS.project}/locations/{SETTINGS.region}/jobs{path}"


def _sched_url(path=""):
    """Cloud Scheduler API v1 URL for jobs in the configured project and region."""
    return (f"https://cloudscheduler.googleapis.com/v1/projects/{SETTINGS.project}"
            f"/locations/{SETTINGS.region}/jobs{path}")


def _slug(text, max_len):
    """Lowercase, replace runs of anything but a-z/0-9 with '-', and cut to max_len.

    Cloud Run job names and label values both accept this alphabet."""
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:max_len].strip("-")   # strip again: the cut may land just after a '-'


def runtime_identity():
    """The account this instance calls Google APIs as (usually a service account).

    Used only to make permission errors actionable, so it never raises."""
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


# ---------------------------------------------------------------------------------
# Who is scheduling?
# On Workbench the instance usually runs as a shared service account, so the API
# identity doesn't tell us which person is using it. We need the person's email to
# name their jobs and to group "my schedules" in the list.
# ---------------------------------------------------------------------------------
USER_FILE = Path.home() / ".config" / "nb_scheduler" / "user"


def _is_person(email):
    """True for a human's email address, False for service accounts and junk."""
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
    """The owner for a new schedule: the email given, else the current user."""
    owner = (owner_email or current_user()).strip().lower()
    if not _is_person(owner):
        raise ValueError("I couldn't tell who you are on this instance. Enter your work email in the form, "
                         "or run nb_scheduler.set_user('you@myguardiangroup.com').")
    return owner


def _owner_label(email):
    """The owner's full email as a label value / folder name (labels allow 63 chars, no '@' or '.')."""
    return _slug(email.replace("@", "_at_"), 63) or "unknown"


def job_name_for(notebook_path, owner_email):
    """nb-<owner>-<notebook>, lowercase, at most 49 characters.

    <owner> is the first 12 characters of the email's local part; <notebook> is the
    file name without .ipynb, cut to whatever room is left. The same notebook and owner
    always give the same name, which is what makes rescheduling update the existing job
    rather than create a second one."""
    owner = _slug(owner_email.split("@")[0], 12) or "user"
    room_for_nb = 49 - len(SETTINGS.job_prefix) - len(owner) - 1   # -1 for the '-' between them
    nb = _slug(Path(notebook_path).stem, room_for_nb) or "notebook"
    return f"{SETTINGS.job_prefix}{owner}-{nb}"


def _check_managed(job_name):
    """Refuse to act on any job not named like ours (a guard against typos deleting other jobs)."""
    if not job_name.startswith(SETTINGS.job_prefix):
        raise ValueError(f"'{job_name}' isn't a notebook schedule (names start with {SETTINGS.job_prefix})")


def _wait_operation(op, what, timeout_s=300):
    """Poll a Cloud Run long-running operation until it finishes; return its response."""
    deadline = time.time() + timeout_s
    while not op.get("done"):
        if time.time() > deadline:
            raise ApiError(f"Timed out waiting for {what}")
        time.sleep(2)
        op = _api("GET", f"https://run.googleapis.com/v2/{op['name']}")
    if "error" in op:
        raise ApiError(f"{what} failed: {op['error'].get('message', op['error'])}")
    return op.get("response", {})


# =================================================================================
# Schedules: friendly choices -> cron, cron -> plain English
# =================================================================================
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _check_cron(cron):
    """Light sanity check: five space-separated fields. Cloud Scheduler does the full check."""
    if len((cron or "").split()) != 5:
        raise ValueError("A cron schedule has 5 parts (minute hour day-of-month month day-of-week), "
                         "e.g. '0 6 * * 1-5'")
    return cron.strip()


def build_cron(frequency, hour=6, minute=0, weekday="Monday", day_of_month=1, custom=""):
    """Turn a choice from the form into a cron expression.

    Cron fields are: minute hour day-of-month month day-of-week."""
    h, m = int(hour), int(minute)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("Time must be between 00:00 and 23:59")

    if frequency == "Every day":
        return f"{m} {h} * * *"
    if frequency == "Weekdays (Mon-Fri)":
        return f"{m} {h} * * 1-5"
    if frequency == "Every week":
        # Cron counts Sunday as 0, Monday as 1 ... Saturday as 6; WEEKDAYS starts at Monday.
        return f"{m} {h} * * {(WEEKDAYS.index(weekday) + 1) % 7}"
    if frequency == "Every month":
        # Capped at 28 so the job runs in February too.
        if not 1 <= int(day_of_month) <= 28:
            raise ValueError("Day of month must be 1-28 (so it runs in every month)")
        return f"{m} {h} {int(day_of_month)} * *"
    if frequency == "Every hour":
        return f"{m} * * * *"   # hour is ignored: runs at minute m of every hour
    if frequency == "Custom (cron)":
        return _check_cron(custom)
    raise ValueError(f"Unknown frequency '{frequency}'")


def describe_cron(cron):
    """Plain-English version of a cron expression, or the expression itself if the
    optional cron_descriptor package isn't installed."""
    try:
        from cron_descriptor import get_description
        return get_description(cron)
    except Exception:  # noqa: BLE001 - the description is cosmetic
        return cron


def _params_to_string(params):
    """Turn notebook parameters into the "a=1,b=2" string run-notebook reads from $PARAMS.

    Accepts a dict, or text with one name=value per line (or comma-separated). Because
    commas separate parameters, names and values can't contain them."""
    if not params:
        return ""
    if isinstance(params, str):
        lines = [line for line in params.replace(",", "\n").splitlines() if line.strip()]
        missing_eq = [line.strip() for line in lines if "=" not in line]
        if missing_eq:
            raise ValueError(f"Parameters must be written name=value; couldn't read: {missing_eq}")
        params = dict(line.split("=", 1) for line in lines)
    bad = [k for k, v in params.items() if "," in str(v) or "," in str(k) or not str(k).strip()]
    if bad:
        raise ValueError(f"Parameter names and values can't contain commas or be blank: {bad}")
    return ",".join(f"{str(k).strip()}={str(v).strip()}" for k, v in params.items())


# =================================================================================
# Main actions
# =================================================================================
def upload_notebook(local_path, owner_email):
    """Copy the notebook (as last saved to disk) to GCS and return its gs:// path.

    The scheduled job always runs this copy, so later edits to the notebook only take
    effect when it is scheduled (or run) again."""
    from google.api_core import exceptions as gexc
    from google.cloud import storage

    path = Path(local_path).expanduser()
    if not path.is_file() or path.suffix != ".ipynb":
        raise FileNotFoundError(f"Not a notebook file: {path}")
    blob_name = f"notebooks/{_owner_label(owner_email)}/{path.name}"
    try:
        (storage.Client(project=SETTINGS.project)
         .bucket(SETTINGS.bucket)
         .blob(blob_name)
         .upload_from_filename(str(path)))
    except gexc.Forbidden:
        # Turn the raw 403 into something the user can act on.
        raise PermissionError(
            f"{runtime_identity()} can't save notebooks to gs://{SETTINGS.bucket}. Ask your admin to add "
            "it to TEAM_MEMBERS in admin-setup.sh and run the script.") from None
    return f"gs://{SETTINGS.bucket}/{blob_name}"


def save_job(job_name, notebook_gcs, owner_email, params="", machine_size=None, timeout_hours=None):
    """Create the Cloud Run job for a notebook, or update it if it already exists."""
    _check_managed(job_name)

    size = machine_size or DEFAULT_MACHINE_SIZE
    if size not in SETTINGS.machine_sizes:
        raise ValueError(f"Unknown machine size '{size}'. Choose one of: {', '.join(SETTINGS.machine_sizes)}")
    cpu, memory = SETTINGS.machine_sizes[size]

    timeout_s = int(float(timeout_hours or SETTINGS.default_timeout_hours) * 3600)
    if not 60 <= timeout_s <= 168 * 3600:   # Cloud Run's limits for a task
        raise ValueError("Time limit must be between 1 minute and 168 hours")

    # run-notebook reads everything it needs from environment variables:
    #   NOTEBOOK       which notebook to execute
    #   OUTPUT_PREFIX  where to write the executed copy (it adds <job>/<YYYY>/<MM>/<DD>/)
    #   PARAMS         optional "a=1,b=2" values injected into the notebook
    env = [{"name": "NOTEBOOK", "value": notebook_gcs},
           {"name": "OUTPUT_PREFIX", "value": f"gs://{SETTINGS.bucket}/notebook-runs"}]
    param_str = _params_to_string(params)
    if param_str:
        env.append({"name": "PARAMS", "value": param_str})

    # Cloud Run v2 Job resource. The two nested "template"s are the execution template
    # (how many tasks per run) and the task template (what each task runs).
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
                "maxRetries": 0,   # a failed notebook usually fails the same way again
                "serviceAccount": SETTINGS.runner_service_account,
            },
        },
    }
    # PATCH with allowMissing=true is an upsert: creates the job or replaces its spec.
    op = _api("PATCH", _run_url(f"/{job_name}"), body=job, params={"allowMissing": "true"})
    _wait_operation(op, f"saving job {job_name}")
    return job_name


def set_schedule(job_name, cron, time_zone=None, description=""):
    """Create or update the Cloud Scheduler job that starts a Cloud Run job on a schedule."""
    _check_managed(job_name)
    sched_id = f"{job_name}-schedule"
    body = {
        "name": f"projects/{SETTINGS.project}/locations/{SETTINGS.region}/jobs/{sched_id}",
        "description": description[:500],   # Cloud Scheduler's limit
        "schedule": _check_cron(cron),
        "timeZone": time_zone or SETTINGS.time_zone,
        # On each tick Scheduler POSTs to the Cloud Run job's :run endpoint, authenticating
        # with an OAuth token for the runner service account (Google APIs take OAuth, not OIDC).
        "httpTarget": {
            "uri": _run_url(f"/{job_name}:run"),
            "httpMethod": "POST",
            "oauthToken": {"serviceAccountEmail": SETTINGS.runner_service_account},
        },
    }
    # Cloud Scheduler has no upsert, so check whether it exists first.
    if _api("GET", _sched_url(f"/{sched_id}"), ok404=True) is None:
        return _api("POST", _sched_url(), body=body)
    return _api("PATCH", _sched_url(f"/{sched_id}"), body=body,
                params={"updateMask": "description,schedule,timeZone,httpTarget"})


def schedule_notebook(notebook_path, cron, params="", machine_size=None, timeout_hours=None,
                      time_zone=None, owner_email=None):
    """Upload the notebook, create/update its job, and schedule it. Returns a summary dict.

    Scheduling the same notebook again updates the existing job and schedule."""
    cron = _check_cron(cron)   # fail before uploading anything
    owner = _resolve_owner(owner_email)
    job_name = job_name_for(notebook_path, owner)
    gcs = upload_notebook(notebook_path, owner)
    save_job(job_name, gcs, owner, params, machine_size, timeout_hours)
    when = describe_cron(cron)
    set_schedule(job_name, cron, time_zone,
                 description=f"{Path(notebook_path).name} | owner {owner} | {when}")
    return {"job": job_name, "notebook": gcs, "schedule": cron, "when": when, "owner": owner}


def run_notebook_now(notebook_path, params="", machine_size=None, timeout_hours=None, owner_email=None):
    """Upload the notebook, create/update its job (leaving any schedule alone) and start one run now."""
    owner = _resolve_owner(owner_email)
    job_name = job_name_for(notebook_path, owner)
    gcs = upload_notebook(notebook_path, owner)
    save_job(job_name, gcs, owner, params, machine_size, timeout_hours)
    run_now(job_name)
    return {"job": job_name, "notebook": gcs, "owner": owner}


def run_now(job_name):
    """Start one run of an existing job (with the notebook copy it already points at)."""
    _check_managed(job_name)
    return _api("POST", _run_url(f"/{job_name}:run"), body={})


def pause(job_name):
    """Stop a job's schedule from firing. The job itself is kept and can still be run by hand."""
    _check_managed(job_name)
    return _api("POST", _sched_url(f"/{job_name}-schedule:pause"))


def resume(job_name):
    """Re-enable a paused schedule."""
    _check_managed(job_name)
    return _api("POST", _sched_url(f"/{job_name}-schedule:resume"))


def delete(job_name):
    """Delete the schedule and the job. The notebook copy and past outputs in GCS are kept.

    Safe to call twice: anything already gone is skipped."""
    _check_managed(job_name)
    # Schedule first, so it can't fire against a half-deleted job.
    _api("DELETE", _sched_url(f"/{job_name}-schedule"), ok404=True)
    op = _api("DELETE", _run_url(f"/{job_name}"), ok404=True)
    if op:
        _wait_operation(op, f"deleting job {job_name}")


# =================================================================================
# Listing
# =================================================================================
# Cloud Run execution status -> word shown in the list.
_STATUS = {"EXECUTION_SUCCEEDED": "Succeeded", "EXECUTION_FAILED": "Failed",
           "EXECUTION_RUNNING": "Running", "EXECUTION_PENDING": "Starting",
           "EXECUTION_CANCELLED": "Cancelled"}

# Cloud Scheduler state -> word shown in the list.
_SCHED_STATE = {"ENABLED": "Active", "PAUSED": "Paused"}


def _paged(url, key):
    """GET every page of a list endpoint and return all items under `key`."""
    items, token = [], None
    while True:
        params = {"pageSize": 200}
        if token:
            params["pageToken"] = token
        page = _api("GET", url, params=params)
        items += page.get(key, [])
        token = page.get("nextPageToken")
        if not token:
            return items


def _fmt_time(ts):
    """RFC 3339 timestamp from the API -> 'YYYY-MM-DD HH:MM' in the team's time zone."""
    if not ts:
        return ""
    t = _dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if ZoneInfo is not None:
        try:
            t = t.astimezone(ZoneInfo(SETTINGS.time_zone))
        except Exception:  # noqa: BLE001 - unknown zone name: fall back to UTC
            pass
    return t.strftime("%Y-%m-%d %H:%M")


def latest_output(job_name):
    """gs:// path and browser link of the newest executed notebook for a job, or (None, None)."""
    from google.cloud import storage
    blobs = list(storage.Client(project=SETTINGS.project).list_blobs(
        SETTINGS.bucket, prefix=f"notebook-runs/{job_name}/"))
    if not blobs:
        return None, None
    newest = max(blobs, key=lambda b: b.updated)
    return (f"gs://{SETTINGS.bucket}/{newest.name}",
            f"https://storage.cloud.google.com/{SETTINGS.bucket}/{newest.name}")


def _job_env(job):
    """The first container's environment variables as a dict."""
    containers = job.get("template", {}).get("template", {}).get("containers") or [{}]
    return {e["name"]: e.get("value", "") for e in containers[0].get("env", [])}


def list_schedules(owner_email=None, with_outputs=True):
    """Notebook jobs (everyone's, or one owner's) with schedule, state and last run.

    with_outputs=False skips the GCS lookup of each job's latest output, which is the
    slow part when there are many jobs."""
    # One call for all schedules, then match them to jobs by name.
    scheds = {s["name"].split("/")[-1]: s for s in _paged(_sched_url(), "jobs")}
    rows = []
    for job in _paged(_run_url(), "jobs"):
        labels = job.get("labels", {})
        if labels.get(MANAGED_LABEL[0]) != MANAGED_LABEL[1]:
            continue   # not one of ours
        if owner_email and labels.get("created-by") != _owner_label(owner_email):
            continue

        name = job["name"].split("/")[-1]
        env = _job_env(job)
        sched = scheds.get(f"{name}-schedule")
        sched_state = sched.get("state", "") if sched else ""
        last = job.get("latestCreatedExecution", {})

        if sched:
            schedule_text = describe_cron(sched["schedule"])
            state_text = _SCHED_STATE.get(sched_state, sched_state)
            next_run = _fmt_time(sched.get("scheduleTime")) if sched_state == "ENABLED" else ""
        else:
            schedule_text, state_text, next_run = "Not scheduled", "-", ""

        if not last:
            last_status = "Never run"
        else:
            last_status = _STATUS.get(last.get("completionStatus"), "")

        row = {
            "job": name,
            "notebook": env.get("NOTEBOOK", "").split("/")[-1],
            "owner": labels.get("created-by", ""),
            "schedule": schedule_text,
            "state": state_text,
            "next_run": next_run,
            "last_run": _fmt_time(last.get("createTime")),
            "last_status": last_status,
            "params": env.get("PARAMS", ""),
            "output": None,
            "output_link": None,
        }
        if with_outputs:
            row["output"], row["output_link"] = latest_output(name)
        rows.append(row)
    return sorted(rows, key=lambda r: (r["owner"], r["notebook"]))


def show():
    """Display the scheduling form (see nb_scheduler.ui)."""
    from .ui import SchedulerUI   # imported here so `import nb_scheduler` doesn't need ipywidgets loaded
    return SchedulerUI().show()