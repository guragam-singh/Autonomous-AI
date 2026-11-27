# Autonomous-AI


## Batch 1: running it

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
conductor ui
pytest -q
```
