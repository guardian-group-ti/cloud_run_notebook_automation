# nb-scheduler

Schedule Workbench notebooks to run as Cloud Run jobs, from a form inside the notebook.

```python
import nb_scheduler
nb_scheduler.show()
```

or from code:

```python
nb_scheduler.schedule_notebook("reports/daily.ipynb", "0 6 * * *", params={"region": "TT"})
```

## Install

```bash
pip install "nb-scheduler @ git+https://github.com/guardian-group-ti/cloud_run_notebook_automation.git@v0.1.0"
```

In a `requirements.txt`:

```
nb-scheduler @ git+https://github.com/guardian-group-ti/cloud_run_notebook_automation.git@v0.1.0
```

## Layout

```
pyproject.toml
src/nb_scheduler/__init__.py   # the scheduler (was nb_scheduler.py)
src/nb_scheduler/ui.py         # the ipywidgets form (was nb_scheduler_ui.py)
```

## Releasing a new version

1. Bump `version` in `pyproject.toml` and `__version__` in `src/nb_scheduler/__init__.py`.
2. Commit, then tag: `git tag v0.1.1 && git push --tags`.
3. Update the tag in the image's `requirements.txt` and rebuild the image.
