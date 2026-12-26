"""Ministry verification gate: fails explicitly until a response format is verified."""

from backend.collectors.monitoring.official_sync import main

if __name__ == "__main__":
    main("saudi_energy")
