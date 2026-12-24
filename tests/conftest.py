import os

# Set before our code is imported, so tests never use the real key from .env.
os.environ["SERVICE_KEY"] = "test-service-key"
