# agent-ceo MCP server over stdio.
#
# Build:   docker build -t agent-ceo-mcp .
# Run:     docker run -i --rm agent-ceo-mcp
#          (the `-i` keeps stdin open; MCP talks over stdio)
FROM python:3.12-slim

WORKDIR /app

# Copy the project files first so the package installs cleanly.
COPY pyproject.toml README.md LICENSE ./
COPY src ./src

# Install the package (pulls in mcp, httpx, pydantic).
RUN pip install --no-cache-dir .

# The console script starts the FastMCP server on stdio.
ENTRYPOINT ["agent-ceo-mcp"]
