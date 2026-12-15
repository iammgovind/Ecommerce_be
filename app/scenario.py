from datetime import datetime

# Fixed story clock for the synthetic incident. All demo data is anchored to this day.
INCIDENT_DATE = datetime(2026, 12, 15)
RELEASE_TIME = INCIDENT_DATE.replace(hour=9, minute=0)
FIRST_FAILURE_TIME = INCIDENT_DATE.replace(hour=9, minute=15)
