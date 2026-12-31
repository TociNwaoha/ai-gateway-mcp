# Working Title

**One API key and one balance for many AI models: chat, images, video, voice and talking avatars. And an MCP server, so you can ask Claude to "make a video of me saying this".**

[![CI](https://github.com/TociNwaoha/ai-gateway-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/TociNwaoha/ai-gateway-mcp/actions/workflows/ci.yml)

The product runs as a private preview, and its full source is private. This repository is its **security core and MCP server**: how API keys are handled, how money is held and charged, and how an AI agent is allowed to spend it. The code is adapted from the product, simplified and laid out for reading, and connected to simulated suppliers with made-up models and prices, so you can run all of it without an account anywhere.

![The home page](docs/images/home.png)

*The product's home page, running locally. Prices are hidden.*

## What to look at

| | Code | Tests |
|---|---|---|
| **API keys** are shown once, stored as a hash, and checked before the request body is read | [`keys.py`](gateway/keys.py) | [`test_keys.py`](tests/test_keys.py) |
| **The MCP server** asks for a yes before it spends real money or puts words in someone's mouth | [`mcp.py`](gateway/mcp.py) | [`test_mcp.py`](tests/test_mcp.py) |
| **Balances** can't be overdrawn, charged twice or rewritten | [`ledger.py`](gateway/ledger.py) | [`test_money.py`](tests/test_money.py) |
| **Signed links** open one file, or add one, without a key | [`signing.py`](gateway/signing.py) | [`test_access.py`](tests/test_access.py) |
| **Customers' links** can't reach the internal network | [`safe_fetch.py`](gateway/safe_fetch.py) | [`test_safe_fetch.py`](tests/test_safe_fetch.py) |
| **Suppliers** fail over without charging the customer or leaking our key | [`suppliers.py`](gateway/suppliers.py) | [`test_money.py`](tests/test_money.py), [`test_keys.py`](tests/test_keys.py) |

More: [how it fits together](docs/ARCHITECTURE.md) · [the MCP server](docs/MCP.md) · [security](SECURITY.md)

## How an API key is handled

```mermaid
sequenceDiagram
    actor You
    participant Server
    participant DB as Database
    participant Supplier
    You->>Server: Make a key with a $5 daily limit
    Server->>DB: Store SHA-256(key), its first 9 characters, the limit
    Server-->>You: The key, once
    You->>Server: Request with the key
    Server->>DB: Look up SHA-256(key)
    Note over Server: Unknown, revoked or paused: 401,<br/>before the body is read
    Server->>DB: In one transaction: check the balance and the key's limit, hold the highest price
    Server->>Supplier: The request, with our supplier key from the environment
    Supplier-->>Server: The reply and what it used
    Server->>DB: Charge the real price once, free the rest
    Server-->>You: The reply and its cost
```

One test makes requests, then dumps the whole database and every log line and looks for the key, the session and the password in them. Another walks every address the app has, so a new one can't be added without a check for signing in.

## Talking to Claude, making videos

![Setting up the MCP server](docs/images/mcp-setup.png)

An agent with a payment method needs limits it can't talk its way past:

1. **A price before a dear job.** Over $0.25, a tool answers with the price and does nothing until it's called again with an amount the user agreed to.
2. **A permission sentence before a talking avatar.** "The face and the voice are mine, made up, or used with the person's permission." It always comes together with the price, and is stored with the time.
3. **A hard stop.** The server can't see the conversation, so an agent could make up a yes. The key's daily limit is checked in the transaction that holds the money, and holds whatever the agent claims.

[The rest of the design](docs/MCP.md)

## Run it

Needs Python 3.12 or newer.

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest                                          # the tests
SECURE_COOKIES=0 uvicorn gateway.app:app        # the server, on http://localhost:8000
pip install mcp && python examples/talking_video.py   # in a second terminal: an agent makes a video
```

The "video" is a placeholder clip. Everything around it is real: the key, the upload link, the price, the permission, the hold and the charge.

## Checks on every push

[The pipeline](.github/workflows/ci.yml) runs the tests on two Python versions, linting with security rules, a secret scan of the whole history, and a check of every dependency for known holes. CodeQL joins them once the repository is public. Dependencies are pinned by hash and actions by commit. It has read-only access, holds no secrets and deploys nothing.

The private app has its own suite of 341 tests, covering the parts that aren't here.

## The rest of the product

| Chat with every model on the same balance | Talking avatars from a photo and some words |
|---|---|
| ![Chat](docs/images/chat.png) | ![Avatars](docs/images/avatar.png) |

It also has an OpenAI-compatible API with streaming, tool calling and JSON output, image making and editing, video, speech, voice cloning with recorded permission, and joining clips into a film. Built with Python, FastAPI, SQLite and plain JavaScript.

## Licence

All rights reserved. You're welcome to read it and run it to try it: see [LICENSE](LICENSE).
