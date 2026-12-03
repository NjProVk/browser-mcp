"""Start the streamable HTTP MCP endpoint on http://127.0.0.1:8000/sse."""

from server import main

if __name__ == "__main__":
    main("streamable-http")
