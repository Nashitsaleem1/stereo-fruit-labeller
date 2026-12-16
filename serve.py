#!/usr/bin/env python3
"""Run the labelling tool for real use (many people at once), with the waitress web server.

    pip install waitress
    LABELTOOL_DATA=/srv/labeltool/data LABELTOOL_SECURE_COOKIE=1 LABELTOOL_BEHIND_PROXY=1 python serve.py --port 8000

Put it behind HTTPS (see DEPLOY.md); it listens on 127.0.0.1 by default so only the proxy can reach it.
`python app.py` is the small development server and is not meant for the internet.
"""
import argparse
import os
import sys

import app as A


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="127.0.0.1", help="127.0.0.1 behind a proxy (default); 0.0.0.0 to listen on all")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--threads", type=int, default=8)
    a = ap.parse_args()
    try:
        from waitress import serve
    except ImportError:
        sys.exit("waitress is not installed: pip install waitress   (or use python app.py only for testing)")
    print(f"labelling tool on http://{a.host}:{a.port}  (data: {A.data_dir()})", flush=True)
    # waitress drops the proxy's headers unless told otherwise; without them every visitor has the proxy's address,
    # so the limits per address (sign-in tries, demo runs) would count everyone as one person
    serve(A.create_app(), host=a.host, port=a.port, threads=a.threads,
          clear_untrusted_proxy_headers=os.environ.get("LABELTOOL_BEHIND_PROXY") != "1")


if __name__ == "__main__":
    main()
