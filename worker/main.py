import logging
import signal

import worker
from ticket_code import get_ticket_secret

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

signal.signal(signal.SIGTERM, lambda *_: worker.shutdown.set())
signal.signal(signal.SIGINT, lambda *_: worker.shutdown.set())

if __name__ == "__main__":
    get_ticket_secret()   # échoue dès le démarrage plutôt qu'au premier billet
    worker.main()
