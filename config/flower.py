"""
Flower configuration.

Flower is a real-time web interface for monitoring and administering Celery.
https://flower.readthedocs.io/

This configuration file is loaded by Flower on startup.
"""

# Broker URL - matches celery_app.py
# Will be overridden by environment variable if set
import os

broker_api = os.environ.get(
    "CELERY_BROKER_URL",
    "sqla+postgresql://transcription:@postgres.grid.local:5432/transcription"
)

# Basic auth (optional - set via environment)
# basic_auth = ["admin:password"]

# Port
port = 5555

# Persistent database for task history
persistent = True
db = "/data/flower.db"

# Enable Prometheus metrics endpoint
# Access at http://flower:5555/metrics
# prometheus_endpoint = True  # This is now default in Flower 2.0+

# Task runtime buckets for histogram (seconds)
task_runtime_metric_buckets = "0.1,0.5,1,2,5,10,30,60,120,300,600,1800,3600,7200"

# Refresh interval for UI (milliseconds)
auto_refresh = 5000

# Maximum number of tasks to keep in memory
max_tasks = 10000

# Log level
logging = "INFO"

# Address to bind
address = "0.0.0.0"

# URL prefix (useful if behind a reverse proxy)
# url_prefix = "/flower"

# Enable debug mode
debug = False

# Natural time display (e.g., "5 minutes ago")
natural_time = True

# Task columns to display
task_columns = "name,uuid,state,args,kwargs,result,received,started,runtime,worker"
