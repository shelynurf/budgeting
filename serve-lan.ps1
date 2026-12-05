# Share the budget app with other devices on your local network (Wi-Fi/LAN). Press Ctrl+C to stop.
# First time: open http://127.0.0.1:8000 on THIS computer to set the app password.
Set-Location -Path $PSScriptRoot
uv run python -m budgeting --lan @args
