"""ipywidgets form for nb_scheduler (nb_scheduler.ui): schedule notebooks and manage existing schedules.

Two tabs:
  * "Schedule a notebook"  pick a notebook, say how often, then Schedule (or Run once now)
  * "My schedules"         table of jobs with run now / pause / resume / delete

All the real work is done by nb_scheduler; this module only collects input, calls it,
and shows the result. Open it with nb_scheduler.show().
"""
from __future__ import annotations

import html
import os
from pathlib import Path

import ipywidgets as w
from IPython.display import display

import nb_scheduler as ns

HOME = Path.home()

# Folders never searched for notebooks: checkpoints, installed packages, and anything
# hidden (any folder whose name starts with '.', e.g. .local, .cache, .git).
SKIP_DIRS = {".ipynb_checkpoints", "imported_notebook_jobs", ".local", ".cache", "site-packages"}

# Colours shared by messages and the results table (Google's palette, readable in light and dark).
BLUE, GREEN, RED, GREY = "#1a73e8", "#188038", "#d93025", "#5f6368"

FREQUENCIES = ["Every day", "Weekdays (Mon-Fri)", "Every week", "Every month",
               "Every hour", "Custom (cron)"]


def find_notebooks(root=HOME, limit=500):
    """Notebook paths under `root`, relative to it and sorted, at most `limit` of them.

    Uses os.walk so skipped folders are never descended into (rglob would still walk
    every file inside .local, virtual environments etc. and only filter afterwards)."""
    root = Path(root)
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        # Editing dirnames in place tells os.walk not to go into those folders.
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        rel_dir = Path(dirpath).relative_to(root)
        found += [str(rel_dir / f) for f in filenames if f.endswith(".ipynb")]
        if len(found) >= limit:
            break
    return sorted(found)[:limit]


def _msg(out, text, kind="info"):
    """Replace what an Output widget shows with one coloured message.

    `text` is HTML, so callers must html.escape anything that came from the user or an API."""
    colour = {"info": BLUE, "ok": GREEN, "error": RED}[kind]
    with out:
        out.clear_output()
        display(w.HTML(f"<div style='color:{colour};white-space:pre-wrap'>{text}</div>"))


def _error_text(e):
    return f"✘ {html.escape(str(e))}"


class SchedulerUI:
    def __init__(self):
        # On a single-user Workbench instance we know who the user is, so the email box
        # is filled in and locked. On a shared instance they type it once and it's saved.
        self.single_user = ns._is_person(ns._metadata("instance/attributes/proxy-user-mail"))
        self.user = ns.current_user()
        self.rows = []   # last result of list_schedules(), shown in tab 2

        self._build_schedule_tab()
        self._build_manage_tab()
        self.tabs = w.Tab(children=[self.schedule_tab, self.manage_tab])
        self.tabs.set_title(0, "Schedule a notebook")
        self.tabs.set_title(1, "My schedules")
        # Load the table only when tab 2 is opened: listing makes several API calls.
        self.tabs.observe(lambda c: self.refresh() if c["new"] == 1 else None, names="selected_index")

    # =============================================================================
    # Tab 1: schedule a notebook
    # =============================================================================
    def _build_schedule_tab(self):
        S = {"description_width": "140px"}             # lines the labels up
        L = lambda: w.Layout(width="520px")  # noqa: E731 - each widget needs its own Layout object

        # --- who and what ---
        self.email = w.Text(value=self.user, placeholder="firstname.lastname@myguardiangroup.com",
                            description="Your work email", style=S, layout=L(), disabled=self.single_user)
        self.nb = w.Dropdown(options=find_notebooks(), description="Notebook", style=S,
                             layout=w.Layout(width="620px"))
        self.reload = w.Button(description="↻", tooltip="Reload notebook list", layout=w.Layout(width="40px"))
        self.reload.on_click(lambda _: setattr(self.nb, "options", find_notebooks()))

        # --- when ---
        # Only the fields that matter for the chosen frequency are shown (_update_visibility).
        self.freq = w.Dropdown(options=FREQUENCIES, description="How often", style=S, layout=L())
        self.hour = w.Dropdown(options=[(f"{h:02d}", h) for h in range(24)], value=6, description="At (hh:mm)",
                               style=S, layout=w.Layout(width="210px"))
        self.minute = w.Dropdown(options=[(f"{m:02d}", m) for m in range(0, 60, 5)], value=0,
                                 layout=w.Layout(width="70px"))
        self.weekday = w.Dropdown(options=ns.WEEKDAYS, description="On", style=S, layout=L())
        self.dom = w.BoundedIntText(value=1, min=1, max=28, description="Day of month", style=S, layout=L())
        self.custom = w.Text(placeholder="e.g. 30 7 * * 1-5", description="Cron", style=S, layout=L())
        self.when = w.HTML()   # live plain-English preview of the schedule

        # --- how ---
        sizes = list(ns.SETTINGS.machine_sizes)
        self.params = w.Textarea(placeholder="Optional, one per line:\nrun_date=today\nregion=TT",
                                 description="Parameters", style=S, layout=w.Layout(width="520px", height="80px"))
        self.size = w.Dropdown(options=sizes,
                               value=ns.DEFAULT_MACHINE_SIZE if ns.DEFAULT_MACHINE_SIZE in sizes else sizes[0],
                               description="Machine size", style=S, layout=L())
        self.timeout = w.BoundedFloatText(value=ns.SETTINGS.default_timeout_hours, min=0.1, max=168, step=0.5,
                                          description="Time limit (hrs)", style=S, layout=L())

        # --- actions ---
        self.btn_schedule = w.Button(description="Schedule", button_style="primary", icon="clock-o")
        self.btn_run = w.Button(description="Run once now", icon="play")
        self.out1 = w.Output()
        self.btn_schedule.on_click(self._on_schedule)
        self.btn_run.on_click(self._on_run_now)

        # Any change to the "when" fields re-checks the schedule and updates the preview.
        for widget in (self.freq, self.hour, self.minute, self.weekday, self.dom, self.custom):
            widget.observe(lambda _: self._update_visibility(), names="value")
        self._update_visibility()

        tip = w.HTML("<i>Edited the notebook? Save it, then click <b>Schedule</b> again to update the copy that "
                     "runs. Parameters need a cell tagged <code>parameters</code> in the notebook.</i>")
        self.schedule_tab = w.VBox([
            self.email,
            w.HBox([self.nb, self.reload]),
            self.freq, w.HBox([self.hour, self.minute]), self.weekday, self.dom, self.custom, self.when,
            self.params, self.size, self.timeout,
            w.HBox([self.btn_schedule, self.btn_run]), tip, self.out1,
        ])

    def _cron(self):
        """The cron expression for the current form values (raises ValueError if invalid)."""
        return ns.build_cron(self.freq.value, self.hour.value, self.minute.value,
                             self.weekday.value, self.dom.value, self.custom.value)

    def _update_visibility(self):
        """Show only the fields the chosen frequency uses, and refresh the schedule preview."""
        f = self.freq.value

        def show(widget, on):
            widget.layout.display = None if on else "none"

        show(self.hour, f not in ("Every hour", "Custom (cron)"))   # hourly runs ignore the hour
        show(self.minute, f != "Custom (cron)")
        show(self.weekday, f == "Every week")
        show(self.dom, f == "Every month")
        show(self.custom, f == "Custom (cron)")
        try:
            cron = self._cron()
            self.when.value = (f"<span style='color:{GREEN}'>Runs: <b>{html.escape(ns.describe_cron(cron))}</b> "
                               f"({html.escape(ns.SETTINGS.time_zone)})</span> "
                               f"&nbsp;<code>{html.escape(cron)}</code>")
        except ValueError as e:
            self.when.value = f"<span style='color:{RED}'>{html.escape(str(e))}</span>"

    def _owner(self):
        """The person using the form: from the instance, or the email typed in (saved for next time)."""
        if not self.single_user:
            self.user = ns.set_user(self.email.value)   # validates, raises ValueError if not an email
        return self.user

    def _common(self):
        """Arguments shared by schedule_notebook() and run_notebook_now()."""
        if not self.nb.value:
            raise ValueError("Pick a notebook first.")
        return dict(notebook_path=str(HOME / self.nb.value), params=self.params.value,
                    machine_size=self.size.value, timeout_hours=self.timeout.value, owner_email=self._owner())

    def _busy(self, on):
        """Disable the action buttons while a request is running, so they can't be double-clicked."""
        for b in (self.btn_schedule, self.btn_run, self.btn_now, self.btn_pause, self.btn_resume, self.btn_delete):
            b.disabled = on

    def _submit(self, out, working, task):
        """Show `working`, run task() with the buttons disabled, and show its message or the error.

        task() returns the HTML success message. Any exception is shown in the form rather
        than raised, because ipywidgets would otherwise hide it in the browser log."""
        self._busy(True)
        _msg(out, working)
        try:
            _msg(out, task(), "ok")
            return True
        except Exception as e:  # noqa: BLE001 - show any failure to the user
            _msg(out, _error_text(e), "error")
            return False
        finally:
            self._busy(False)

    def _on_schedule(self, _):
        def task():
            r = ns.schedule_notebook(cron=self._cron(), **self._common())
            return (f"✔ Scheduled <b>{html.escape(self.nb.value)}</b>: {html.escape(r['when'])}.\n"
                    f"Job: {r['job']}\n"
                    f"Results will appear under gs://{ns.SETTINGS.bucket}/notebook-runs/{r['job']}/ "
                    "and in the 'My schedules' tab.")
        self._submit(self.out1, "Saving the notebook copy, job and schedule…", task)

    def _on_run_now(self, _):
        def task():
            r = ns.run_notebook_now(**self._common())
            return (f"✔ Started <b>{html.escape(self.nb.value)}</b> (job {r['job']}). "
                    "Check 'My schedules' for the result in a few minutes.")
        self._submit(self.out1, "Saving the notebook copy and starting a run…", task)

    # =============================================================================
    # Tab 2: manage schedules
    # =============================================================================
    def _build_manage_tab(self):
        self.mine = w.ToggleButtons(options=["Mine", "Whole team"], value="Mine")
        self.btn_refresh = w.Button(description="Refresh", icon="refresh")
        self.table = w.HTML()
        self.pick = w.Dropdown(description="Schedule", layout=w.Layout(width="520px"))
        self.btn_now = w.Button(description="Run now", icon="play")
        self.btn_pause = w.Button(description="Pause", icon="pause")
        self.btn_resume = w.Button(description="Resume", icon="play-circle")
        self.btn_delete = w.Button(description="Delete", button_style="danger", icon="trash")
        # Deleting needs this ticked first; it's unticked again after every attempt.
        self.confirm = w.Checkbox(description="Yes, delete it (past results are kept)", indent=False)
        self.out2 = w.Output()

        self.btn_refresh.on_click(lambda _: self.refresh())
        self.mine.observe(lambda _: self.refresh(), names="value")
        self.btn_now.on_click(lambda _: self._action(ns.run_now, "Started a run of"))
        self.btn_pause.on_click(lambda _: self._action(ns.pause, "Paused"))
        self.btn_resume.on_click(lambda _: self._action(ns.resume, "Resumed"))
        self.btn_delete.on_click(self._on_delete)

        self.manage_tab = w.VBox([
            w.HBox([self.mine, self.btn_refresh]), self.table, self.pick,
            w.HBox([self.btn_now, self.btn_pause, self.btn_resume, self.btn_delete]), self.confirm, self.out2,
        ])

    def refresh(self):
        """Reload the list of schedules (mine or the whole team's) and redraw the table."""
        self.table.value = "<i>Loading…</i>"
        try:
            owner = self._owner() if self.mine.value == "Mine" else None
            self.rows = ns.list_schedules(owner)
        except Exception as e:  # noqa: BLE001
            self.table.value = f"<span style='color:{RED}'>{_error_text(e)}</span>"
            return
        self.table.value = self._render(self.rows)
        # Dropdown shows "notebook  (job)" but its value is the job name the actions need.
        self.pick.options = [(f"{r['notebook']}  ({r['job']})", r["job"]) for r in self.rows]

    @staticmethod
    def _render(rows):
        """The schedules as an HTML table. Every value from the API is escaped."""
        if not rows:
            return "<i>No scheduled notebooks yet.</i>"
        status_colour = {"Succeeded": GREEN, "Failed": RED, "Running": BLUE, "Starting": BLUE}
        cell = "padding:4px 8px"

        head = ["Notebook", "Owner", "Schedule", "State", "Next run", "Last run", "Result", "Latest output"]
        header = "".join(f"<th style='text-align:left;{cell}'>{h}</th>" for h in head)

        body = []
        for r in rows:
            # Owner labels look like "first-last-at-company-com"; show just the person's part.
            owner = r["owner"].split("-at-")[0]
            plain = [r["notebook"], owner, r["schedule"], r["state"], r["next_run"], r["last_run"]]
            tds = "".join(f"<td style='{cell}'>{html.escape(str(v))}</td>" for v in plain)

            status = r["last_status"]
            tds += (f"<td style='{cell};color:{status_colour.get(status, GREY)}'>"
                    f"<b>{html.escape(status)}</b></td>")

            link = (f"<a href='{html.escape(r['output_link'])}' target='_blank'>open</a>"
                    if r.get("output_link") else "")
            tds += f"<td style='{cell}'>{link}</td>"
            body.append(f"<tr style='border-top:1px solid #ddd'>{tds}</tr>")

        return (f"<table style='border-collapse:collapse;font-size:13px'>"
                f"<tr>{header}</tr>{''.join(body)}</table>")

    def _action(self, fn, verb):
        """Run fn(job_name) on the selected schedule, report it, and refresh the table on success."""
        job = self.pick.value
        if not job:
            _msg(self.out2, "Pick a schedule first.", "error")
            return

        def task():
            fn(job)
            return f"✔ {verb} {html.escape(job)}."

        if self._submit(self.out2, f"Working on {html.escape(job)}…", task):
            self.refresh()

    def _on_delete(self, _):
        if not self.confirm.value:
            _msg(self.out2, "Tick the confirmation box to delete.", "error")
            return
        self.confirm.value = False   # one tick allows one delete
        self._action(ns.delete, "Deleted")

    def show(self):
        display(self.tabs)
        return self