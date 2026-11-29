import logging
import signal

import worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

signal.signal(signal.SIGTERM, lambda *_: worker.shutdown.set())
signal.signal(signal.SIGINT, lambda *_: worker.shutdown.set())

if __name__ == "__main__":
    worker.main()
