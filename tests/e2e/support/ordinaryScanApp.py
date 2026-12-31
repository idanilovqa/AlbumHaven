"""Diagnosis on a trial branch: the production app with its worker process over a library of real files.

Runs until its standard input closes. The worker runs every lane but the folder watcher, which would store a changed
song before the scan under measurement sees it.
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path


def main() -> None:
    port, temp_root, runtime_url = int(sys.argv[1]), Path(sys.argv[2]), os.environ["ORDINARY_SCAN_RUNTIME_URL"]
    from tests.e2e.support import isolatedLibraryApp, isolatedPostgres, scanProbe

    isolatedLibraryApp.configure_isolated_environment(temp_root, runtime_url, 9)  # nothing listens there
    isolatedPostgres.configure_performance_auth_environment(port)
    os.environ["ALBUM_HAVEN_BACKGROUND_MODE"] = "worker"
    os.environ["ALBUM_HAVEN_WORKER_ROLES"] = "scan,projections,covers,integrations,maintenance"
    os.environ["MUSICBRAINZ_ENABLED"] = "0"
    isolatedPostgres.provision_performance_auth_owner(runtime_url)

    import uvicorn
    from music_app import create_asgi_app
    from music_app.worker.supervisor import start_worker_supervisor

    app = create_asgi_app()
    scanProbe.install("server")
    isolatedPostgres.prepare_app_to_serve(app)
    worker = start_worker_supervisor(app.state.config, source=isolatedLibraryApp.ROOT,
                                     stderr_path=temp_root / "worker.log")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))

    def stop_when_told() -> None:
        sys.stdin.buffer.read()
        server.should_exit = True

    threading.Thread(target=stop_when_told, daemon=True).start()
    try:
        server.run()
    finally:
        if worker is not None:
            worker.stop(timeout_seconds=30)


if __name__ == "__main__":
    main()
