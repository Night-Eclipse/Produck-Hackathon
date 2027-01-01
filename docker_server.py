"""Container entry point. Use the loopback-only port mapping in compose.yaml."""
import signal
from server import Handler, Server


def stop(signum, frame):
    raise SystemExit(0)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, stop)
    with Server(('0.0.0.0', 8765), Handler) as app:
        print('ProofSearch ready. Open http://127.0.0.1:8765/ on the Docker host.')
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass
