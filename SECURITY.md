# Security

## Report a problem

Please use **Report a vulnerability** on this repository's Security tab, not a public issue.

## What is protected, and how

Each line is something a test checks.

### API keys
| Risk | What stops it |
|---|---|
| The database or a log leaks | Only a SHA-256 hash and the first nine characters are stored. A key is 36 random bytes, so its hash can't be guessed back. `test_keys_passwords_and_sessions_are_never_written_down` |
| A key leaks | Revoking works on the next request, and kills the upload links the key made. A daily limit caps the loss. `test_a_revoked_key_or_a_paused_account_stops_at_once`, `test_a_daily_limit_holds` |
| Someone tries keys | 60 wrong ones a minute from one address, then 429. An IPv6 /64 counts as one address. `test_guessing_keys_is_slowed_down` |
| Large requests without a key | The key is checked before any of the body is read. `test_a_bad_key_is_turned_away_before_the_body_is_read` |
| An agent pastes the key into a command | Upload links work without it: they can only add a photo, for half an hour. `test_an_upload_link_only_adds` |
| A supplier repeats our key in an error | It's cut out before logging, and customers get our own words. `test_supplier_keys_stay_out_of_errors_and_logs` |

### Accounts
| Risk | What stops it |
|---|---|
| Passwords are guessed from a leak | Salted scrypt. Sessions are stored as hashes. `test_passwords_are_salted_and_slow` |
| Another website acts for a signed-in user | Changes need a header that other sites can't send. `test_another_website_cannot_act_for_a_signed_in_user` tries every address |
| One customer reaches another's things | Every lookup includes the account. Someone else's file, job or key answers like a missing one. `test_one_customer_never_reaches_anothers_things` |
| An address without a check is added | `test_nothing_private_opens_without_signing_in` walks all of them |

### Money
| Risk | What stops it |
|---|---|
| Many requests at once overdraw a balance | The highest price is held in one write transaction with every limit. `test_requests_at_the_same_moment_cannot_overdraw` |
| A charge or a payment counts twice | A unique reference for each ledger entry, and requests that settle once. `test_a_request_settles_once`, `test_a_payment_is_credited_once` |
| History is changed | Database triggers refuse edits and deletes. `test_the_ledger_cannot_be_rewritten` |
| A forged payment | HMAC signature, five-minute window, amount compared with our own record. `test_a_forged_old_or_changed_payment_is_refused` |

### Files and links
| Risk | What stops it |
|---|---|
| A link reaches the internal network | The name is looked up once, every address must be public, and we connect to the one we checked. No redirects. `test_safe_fetch.py` |
| A signed link is changed or reused | The signature covers what it opens and until when, and each kind of link signs different text. `test_a_file_link_opens_one_file_for_a_while`, `test_a_changed_upload_link_is_dead` |
| An upload isn't a photo | Its type is read from its first bytes. `test_only_photos_are_kept` |
| Huge uploads | Bytes are counted as they arrive, so leaving out the length doesn't help. `test_a_large_body_is_refused_even_when_sent_in_pieces` |

## What it can't do

- **It can't tell a real yes from one an agent made up.** The MCP server never sees the conversation. A key's daily limit is the hard stop, so set one on any key you give an agent.
- **Whoever has a signed link can use it** until it expires. That's what makes it work without a key.
- **Rate limits live in one process.** Running several would need a shared store.
- This repository is for reading and trying. It leaves out things a public service needs, such as confirming email addresses.
