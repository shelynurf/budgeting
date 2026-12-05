"""Run the app.

    uv run python -m budgeting          # this computer only: http://127.0.0.1:5000
    uv run python -m budgeting --lan    # also other devices on your network (password required): port 8000
"""

import argparse
import os
import socket

from .app import create_app
from .db import db_path


def lan_addresses():
    """IPv4 addresses of this computer on the local network (best effort)."""
    found = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.0.1", 9))  # no packet is sent; this only picks the outgoing interface
            found.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        found.update(a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    return sorted(a for a in found if not a.startswith(("127.", "169.254.")))


def main():
    parser = argparse.ArgumentParser(prog="budgeting")
    parser.add_argument("--lan", action="store_true",
                        help="also listen on your local network (asks for the app password)")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()
    from waitress import serve

    if args.lan:
        port = args.port or int(os.environ.get("PORT", "8000"))
        app = create_app(lan=True)
        print(f"Budget (network mode) — data: {db_path()}")
        print(f"  On this computer:   http://127.0.0.1:{port}   (set the app password here the first time)")
        for ip in lan_addresses():
            print(f"  Other devices:      http://{ip}:{port}")
        print("  Every device must sign in with the app password. Press Ctrl+C to stop.")
        serve(app, host="0.0.0.0", port=port, threads=6)
    else:
        port = args.port or int(os.environ.get("PORT", "5000"))
        app = create_app()
        print(f"Budget is running at http://127.0.0.1:{port}  (data: {db_path()})")
        # This computer only: there is no login in local mode.
        serve(app, host="127.0.0.1", port=port, threads=6)


if __name__ == "__main__":
    main()
