# How it fits together

```mermaid
flowchart LR
    B[Browser] -->|session cookie| G
    S[OpenAI SDKs<br/>and scripts] -->|API key| G
    C[Claude and<br/>other agents] -->|API key, over MCP| G
    subgraph App[One Python process]
      G[Guard<br/>size, key, headers] --> A[Accounts and keys]
      G --> API[API]
      G --> M[MCP server]
      API --> L[Ledger<br/>hold, then charge]
      M --> L
      L --> R[Supplier routing]
    end
    A --> D[(SQLite)]
    L --> D
    R --> S1[Supplier A]
    R --> S2[Supplier B]
    P[Payment processor] -->|signed webhook| L
```

## A request, step by step

1. **Guard** ([`app.py`](../gateway/app.py)). A body declared too large, or a change on `/v1` without a valid key: refused before the body is read. Every answer gets the security headers.
2. **Limits** ([`limits.py`](../gateway/limits.py), [`ledger.py`](../gateway/ledger.py)). The account's rate limit, then in one transaction the platform's daily cap, the balance and the key's daily limit. The highest possible price goes on hold.
3. **Supplier** ([`suppliers.py`](../gateway/suppliers.py)). The first healthy one is asked. If it fails before any text has arrived, the next one gets the request. After three failures in a row, one rests for a minute.
4. **Settling** ([`ledger.py`](../gateway/ledger.py)). The real usage is charged once, never above the hold. A failure is free. If a supplier never says what it used, the hold waits for a person.

```mermaid
stateDiagram-v2
    [*] --> reserved: hold the highest price
    reserved --> settled: charge what was used
    reserved --> released: it failed, so it's free
    reserved --> review: no usage reported
    review --> settled
    review --> released
```

## Choices, and what they cost

**A sum instead of a stored balance.** The balance is the ledger's sum minus the holds. It's a little more work for each request, and there is no second number that can disagree.

**Whole nano-dollars.** Prices can be fractions of a cent for a thousand tokens. Integers never drift the way floats do.

**SQLite and one process.** One writer makes "check the balance, then hold" simple to get right, and there is one file to back up. The price is a ceiling: running several processes means moving to PostgreSQL and a shared rate limiter. The queries are plain SQL, so that move is known work, and it hasn't been needed for a preview.

**No failover once text has been sent.** Starting again on another supplier would show half of one answer followed by a different one. The customer gets an error and isn't charged.

**SHA-256 for keys and scrypt for passwords.** A slow hash protects something people can guess. A random key can't be guessed, and it's checked on every request, so a fast hash is the right one.
