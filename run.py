#!/usr/bin/env python3
"""Launch the Rhapsode server."""
import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=7860,
        reload=True,
        reload_dirs=[".", "services", "models", "templates", "static"],
    )
