"""Thalika Studio launcher: python run_app.py

Reload watches only the app/ code folder, so job files written during
Kaggle voice (jobs/, voice output, images) can no longer restart the
server and kill the voice watcher. Resource-bank data inside app/ is
excluded for the same reason.
"""
import uvicorn

from app.network import FIREWALL_HELP_MY, server_info


def main() -> None:
    info = server_info(8000)
    print(f"Thalika Studio (this PC): {info['local_url']}", flush=True)
    print(f"Phone / other devices: {info['lan_url']}  (same Wi-Fi)", flush=True)
    print(f"LAN help: {FIREWALL_HELP_MY}", flush=True)
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        reload_dirs=["app"],
        reload_excludes=["app/resource-bank/*", "*.bak*"],
    )


if __name__ == "__main__":
    main()
