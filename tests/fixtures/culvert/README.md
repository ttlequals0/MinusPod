# Fixtures

One JSON transcript per scenario, written by hand from [protocol.md](../protocol.md). `index.json` lists them. MinusPod's fake relay and Culvert's tests replay the same files.

## index.json

```json
{"contract": "0.1.0", "fixtures": [{"name": "get_feed", "file": "get_feed.json", "description": "..."}]}
```

## Transcript

```json
{
  "name": "get_feed",
  "contract": "0.1.0",
  "description": "One line.",
  "steps": [ ... ]
}
```

`steps` are in wire order. Every step has an `actor` (`app`, `relay` or `listener`) and a `kind`. All header names are lowercase.

| Kind | Actor | Keys | Meaning |
|---|---|---|---|
| `connect` | app | `headers`, `conn`? | The upgrade request with the connect headers. |
| `upgrade` | relay | `status`, `headers`, `conn`? | The upgrade answer. A non-101 status ends the attempt. |
| `text` | app or relay | `frame`, `conn`? | A text frame, an object with a `type`. |
| `binary` | app | `id`, `payload_b64`, `conn`? | A binary frame. `payload_b64` is the payload only, without the 4-byte id, which `id` carries. |
| `http_request` | listener | `method`, `path`, `query`, `headers`, `ip`, `stream`? | A request to `/r/<token>/...`. `path` is the full path, `query` has no `?`. |
| `http_response` | relay | `status`, `headers`, `body_b64`, `stream`? | The answer the listener gets. |
| `close` | app or relay | `code`, `conn`? | A WebSocket close. |
| `listener_disconnect` | listener | `stream` | The listener goes away before the response ends. |

- `conn` names the socket, a string. It defaults to one socket when absent. Use it when a transcript has more than one connection.
- `stream` is the relay-assigned id of the stream that carries a listener request. It is set on `http_request`, `http_response` and `listener_disconnect` whenever a `req` frame exists for the request, and absent for requests the Worker answers alone.
- For a relayed request, `req.path`, `req.query` and `req.clientIp` follow from the `http_request`, `req.headers` is its headers cut to the forwarded allowlist, and `http_response.headers` equals the headers of the `res` frame. `http_response.body_b64` is the concatenation of that stream's binary payloads. A relay-generated failure (502, 504) has an empty body and one `X-Culvert` header. The security headers the relay adds to every listener response (see protocol.md) are not listed in transcripts.
- `body_b64` is empty for a response with no body.
- Tokens, secrets and keys are generated placeholders. The token never appears in `req.path`.
