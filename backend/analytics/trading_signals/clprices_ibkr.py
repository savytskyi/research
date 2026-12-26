"""Run the continuous CL validation report."""

import sys

from backend.markets.pricing.clprices_ibkr import main

if __name__ == "__main__":
    sys.exit(main())
