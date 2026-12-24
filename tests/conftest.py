import os

# Set before our code is imported, so tests never use the real key from .env.
os.environ["SERVICE_KEY"] = "test-service-key"
os.environ["MCP_SERVER_URL"] = "http://localhost:9000/mcp"
os.environ["COGNITO_REGION"] = "ap-southeast-2"
os.environ["COGNITO_USER_POOL_ID"] = "ap-southeast-2_TEST"
os.environ["COGNITO_CLIENT_ID"] = "test-client"
os.environ["COGNITO_DOMAIN"] = "https://login.example.com"
