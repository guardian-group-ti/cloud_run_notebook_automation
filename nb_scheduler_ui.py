"""ipywidgets form for nb_scheduler: schedule notebooks and manage existing schedules."""
from __future__ import annotations

import html
from pathlib import Path

import ipywidgets as w
from IPython.display import display

import nb_scheduler as ns

HOME = Path.home()
SKIP_DIRS = {".ipynb_checkpoints", "imported_notebook_jobs", ".local", ".cache", "site-packages"}


def find_notebooks(root=HOME, limit=500):
    found = []
    for p in sorted(Path(root).rglob("*.ipynb")):
        if any(part in SKIP_DIRS or part.startswith(".") for part in p.relative_to(root).parts[:-1]):
            continue
        found.append(str(p.relative_to(root)))
        if len(found) >= limit:
            break
    return found


def _msg(out, text, kind="info"):
    colour = {"info": "#1a73e8", "ok": "#188038", "error": "#d93025"}[kind]
    with out:
        out.clear_output()
        display(w.HTML(f"<div style='color:{colour};white-space:pre-wrap'>{text}</div>"))


class SchedulerUI:
    def __init__(self):
        self.single_user = ns._is_person(ns._metadata("instance/attributes/proxy-user-mail"))
        self.user = ns.current_user()
        self.rows = []
        self._build_schedule_tab()
        self._build_manage_tab()
        self.tabs = w.Tab(children=[self.schedule_tab, self.manage_tab])
        self.tabs.set_title(0, "Schedule a notebook")
        self.tabs.set_title(1, "My schedules")
        self.tabs.observe(lambda c: self.refresh() if c["name"] == "selected_index" and c["new"] == 1 else None)

    # ---------------- Tab 1: schedule a notebook ----------------
    def _build_schedule_tab(self):
        S = {"description_width": "140px"}
        L = lambda: w.Layout(width="520px")  # noqa: E731 - each widget needs its own Layout
        self.email = w.Text(value=self.user, placeholder="firstname.lastname@myguardiangroup.com",
                            description="Your work email", style=S, layout=L(), disabled=self.single_user)
        self.nb = w.Dropdown(options=find_notebooks(), description="Notebook", style=S, layout=w.Layout(width="620px"))
        self.reload = w.Button(description="↻", tooltip="Reload notebook list", layout=w.Layout(width="40px"))
        self.reload.on_click(lambda _: setattr(self.nb, "options", find_notebooks()))

        self.freq = w.Dropdown(options=["Every day", "Weekdays (Mon-Fri)", "Every week", "Every month",
                                        "Every hour", "Custom (cron)"], description="How often", style=S, layout=L())
        self.hour = w.Dropdown(options=[(f"{h:02d}", h) for h in range(24)], value=6, description="At (hh:mm)",
                               style=S, layout=w.Layout(width="210px"))
        self.minute = w.Dropdown(options=[(f"{m:02d}", m) for m in range(0, 60, 5)], value=0,
                                 layout=w.Layout(width="70px"))
        self.weekday = w.Dropdown(options=ns.WEEKDAYS, description="On", style=S, layout=L())
        self.dom = w.BoundedIntText(value=1, min=1, max=28, description="Day of month", style=S, layout=L())
        self.custom = w.Text(placeholder="e.g. 30 7 * * 1-5", description="Cron", style=S, layout=L())
        self.when = w.HTML()

        self.params = w.Textarea(placeholder="Optional, one per line:\nrun_date=today\nregion=TT",
                                 description="Parameters", style=S, layout=w.Layout(width="520px", height="80px"))
        self.size = w.Dropdown(options=list(ns.SETTINGS.machine_sizes), value="Medium (2 CPU, 4 GB)",
                               description="Machine size", style=S, layout=L())
        self.timeout = w.BoundedFloatText(value=ns.SETTINGS.default_timeout_hours, min=0.1, max=168, step=0.5,
                                          description="Time limit (hrs)", style=S, layout=L())

        self.btn_schedule = w.Button(description="Schedule", button_style="primary", icon="clock-o")
        self.btn_run = w.Button(description="Run once now", icon="play")
        self.out1 = w.Output()
        self.btn_schedule.on_click(self._on_schedule)
        self.btn_run.on_click(self._on_run_now)

        for widget in (self.freq, self.hour, self.minute, self.weekday, self.dom, self.custom):
            widget.observe(lambda _: self._update_visibility(), names="value")
        self._update_visibility()

        tip = w.HTML("<i>Edited the notebook? Save it, then click <b>Schedule</b> again to update the copy that "
                     "runs. Parameters need a cell tagged <code>parameters</code> in the notebook.</i>")
        self.schedule_tab = w.VBox([
            self.email,
            w.HBox([self.nb, self.reload]), self.freq, w.HBox([self.hour, self.minute]),
            self.weekday, self.dom, self.custom, self.when,
            self.params, self.size, self.timeout,
            w.HBox([self.btn_schedule, self.btn_run]), tip, self.out1,
        ])

    def _cron(self):
        return ns.build_cron(self.freq.value, self.hour.value, self.minute.value,
                             self.weekday.value, self.dom.value, self.custom.value)

    def _update_visibility(self):
        f = self.freq.value
        show = lambda widget, on: setattr(widget.layout, "display", None if on else "none")  # noqa: E731
        show(self.hour, f not in ("Every hour", "Custom (cron)"))
        show(self.minute, f != "Custom (cron)")
        show(self.weekday, f == "Every week")
        show(self.dom, f == "Every month")
        show(self.custom, f == "Custom (cron)")
        try:
            cron = self._cron()
            self.when.value = (f"<span style='color:#188038'>Runs: <b>{html.escape(ns.describe_cron(cron))}</b> "
                               f"({html.escape(ns.SETTINGS.time_zone)})</span> &nbsp;<code>{cron}</code>")
        except ValueError as e:
            self.when.value = f"<span style='color:#d93025'>{html.escape(str(e))}</span>"

    def _owner(self):
        """The person scheduling: from the instance, or the email typed in (saved for next time)."""
        if not self.single_user:
            self.user = ns.set_user(self.email.value)
        return self.user

    def _common(self):
        if not self.nb.value:
            raise ValueError("Pick a notebook first.")
        return dict(notebook_path=str(HOME / self.nb.value), params=self.params.value,
                    machine_size=self.size.value, timeout_hours=self.timeout.value, owner_email=self._owner())

    def _busy(self, on):
        self.btn_schedule.disabled = self.btn_run.disabled = on

    def _on_schedule(self, _):
        self._busy(True)
        _msg(self.out1, "Saving the notebook copy, job and schedule…")
        try:
            r = ns.schedule_notebook(cron=self._cron(), **self._common())
            _msg(self.out1, f"✔ Scheduled <b>{html.escape(self.nb.value)}</b>: {html.escape(r['when'])}.\n"
                            f"Job: {r['job']}\nResults will appear under gs://{ns.SETTINGS.bucket}/notebook-runs/"
                            f"{r['job']}/ and in the 'My schedules' tab.", "ok")
        except Exception as e:  # noqa: BLE001 - show any failure to the user
            _msg(self.out1, f"✘ {html.escape(str(e))}", "error")
        finally:
            self._busy(False)

    def _on_run_now(self, _):
        self._busy(True)
        _msg(self.out1, "Saving the notebook copy and starting a run…")
        try:
            r = ns.run_notebook_now(**self._common())
            _msg(self.out1, f"✔ Started <b>{html.escape(self.nb.value)}</b> (job {r['job']}). "
                            "Check 'My schedules' for the result in a few minutes.", "ok")
        except Exception as e:  # noqa: BLE001
            _msg(self.out1, f"✘ {html.escape(str(e))}", "error")
        finally:
            self._busy(False)

    # ---------------- Tab 2: manage schedules ----------------
    def _build_manage_tab(self):
        self.mine = w.ToggleButtons(options=["Mine", "Whole team"], value="Mine")
        self.btn_refresh = w.Button(description="Refresh", icon="refresh")
        self.table = w.HTML()
        self.pick = w.Dropdown(description="Schedule", layout=w.Layout(width="520px"))
        self.btn_now = w.Button(description="Run now", icon="play")
        self.btn_pause = w.Button(description="Pause", icon="pause")
        self.btn_resume = w.Button(description="Resume", icon="play-circle")
        self.btn_delete = w.Button(description="Delete", button_style="danger", icon="trash")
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
        self.table.value = "<i>Loading…</i>"
        try:
            owner = None
            if self.mine.value == "Mine":
                owner = self.user if self.single_user else ns.set_user(self.email.value)
            self.rows = ns.list_schedules(owner)
        except Exception as e:  # noqa: BLE001
            self.table.value = f"<span style='color:#d93025'>✘ {html.escape(str(e))}</span>"
            return
        self.table.value = self._render(self.rows)
        self.pick.options = [(f"{r['notebook']}  ({r['job']})", r["job"]) for r in self.rows]

    @staticmethod
    def _render(rows):
        if not rows:
            return "<i>No scheduled notebooks yet.</i>"
        colour = {"Succeeded": "#188038", "Failed": "#d93025", "Running": "#1a73e8", "Starting": "#1a73e8"}
        head = ["Notebook", "Owner", "Schedule", "State", "Next run", "Last run", "Result", "Latest output"]
        cells = "".join(f"<th style='text-align:left;padding:4px 8px'>{h}</th>" for h in head)
        body = ""
        for r in rows:
            link = (f"<a href='{html.escape(r['output_link'])}' target='_blank'>open</a>"
                    if r.get("output_link") else "")
            vals = [r["notebook"], r["owner"].split("-at-")[0], r["schedule"], r["state"], r["next_run"],
                    r["last_run"]]
            tds = "".join(f"<td style='padding:4px 8px'>{html.escape(str(v))}</td>" for v in vals)
            st = r["last_status"]
            tds += f"<td style='padding:4px 8px;color:{colour.get(st, '#5f6368')}'><b>{html.escape(st)}</b></td>"
            tds += f"<td style='padding:4px 8px'>{link}</td>"
            body += f"<tr style='border-top:1px solid #ddd'>{tds}</tr>"
        return f"<table style='border-collapse:collapse;font-size:13px'><tr>{cells}</tr>{body}</table>"

    def _action(self, fn, verb):
        if not self.pick.value:
            _msg(self.out2, "Pick a schedule first.", "error")
            return
        try:
            fn(self.pick.value)
            _msg(self.out2, f"✔ {verb} {self.pick.value}.", "ok")
            self.refresh()
        except Exception as e:  # noqa: BLE001
            _msg(self.out2, f"✘ {html.escape(str(e))}", "error")

    def _on_delete(self, _):
        if not self.confirm.value:
            _msg(self.out2, "Tick the confirmation box to delete.", "error")
            return
        self.confirm.value = False
        self._action(ns.delete, "Deleted")

    def show(self):
        display(self.tabs)
        return self
