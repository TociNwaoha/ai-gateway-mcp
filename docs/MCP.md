# The MCP server

It lets Claude Code and other agents make images and videos on a customer's account. In the product it's how you go from a photo and a sentence to a finished video without leaving the conversation.

```mermaid
sequenceDiagram
    actor User
    participant Claude
    participant MCP as MCP server
    User->>Claude: Make a video of me saying this. My photo is me.png
    Claude->>MCP: get_upload_link
    MCP-->>Claude: A link for half an hour, without the key in it
    Claude->>MCP: Uploads the photo
    Claude->>MCP: make_avatar(photo, words)
    MCP-->>Claude: Not started. It costs $2.00. Ask the user, and show this sentence
    Claude->>User: $2.00. Is the face yours, or do you have permission?
    User->>Claude: Yes to both
    Claude->>MCP: make_avatar(..., approved_usd: 2, user_confirmed: true)
    MCP-->>Claude: Started, job_...
    Claude->>MCP: check_job
    MCP-->>Claude: Done: the link, and what it cost
```

## Connect it

With the server running and a key from `POST /api/keys`:

```sh
claude mcp add --transport http media http://localhost:8000/v1/mcp --header "Authorization: Bearer sk-..."
```

[`examples/talking_video.py`](../examples/talking_video.py) goes through the whole conversation above with the official MCP client.

## Tools

| Here | What it does | Spends |
|---|---|---|
| `how_to` | Recipes for jobs with several steps | |
| `list_models` | Models and prices | |
| `get_upload_link` | Takes a photo from the user's computer | |
| `list_my_files` | Finds earlier results | |
| `make_image` | Makes pictures | ✓ |
| `make_avatar` | Makes a person in a photo say your words | ✓ |
| `check_job` | Says whether a video is done | |

The product has 13, with editing, video from a description, speech, voice cloning and joining clips.

## Design

**"Not started" isn't an error.** A tool that needs a yes answers normally, with the price, what to tell the user and what to pass next. Marked as an error, an agent might try to fix it by itself. This way the next step is to ask.

**A yes to the price isn't a yes to the permission.** They are separate fields, always shown together so the user is asked once. `user_confirmed` has to be a real `true`: the text `"true"` is refused.

**Unknown fields are refused.** If an agent misspells `approved_usd`, it hears about it instead of having it ignored.

**Only the user's own message is a yes.** The instructions say so, because text in a file or on a web page can pretend to be one. Instructions can be ignored, so the key's daily limit holds even if they are.

**No session.** Each request stands alone, so a restart loses nothing and a job started in one conversation can be picked up in another.

**Short descriptions.** Claude Code cuts instructions and tool descriptions at 2,048 characters without saying so. A test keeps them under 2,000, and longer advice sits behind `how_to`.

**Browsers are kept out.** A request with another site's `Origin` is refused, so a web page can't use a server through its visitor.
