# Python Client

`potato.client.PotatoClient` talks to a running Potato server: sign in,
read and save annotations, move through the queue, and call the admin
endpoints. It ships with Potato (`pip install potato-annotation`) and needs
only `requests`.

```python
from potato.client import PotatoClient, PotatoError

# As a person, with a personal API token (api_tokens.enabled on the server)
potato = PotatoClient("https://potato.example.org", token=os.environ["POTATO_TOKEN"])

# ...or by signing in, which keeps a session cookie
potato = PotatoClient("http://localhost:8000")
potato.login("alice", "secret")
```

The base URL includes any path prefix the study is served under
(`https://host/study1`).

## Annotating

```python
item = potato.current_item()            # {"id", "current_index", "data", ...}
potato.save(item["id"],
            labels={"sentiment": "positive",          # radio / select
                    "topics": ["cost", "access"]},   # multiselect: the whole answer
            spans=[{"schema": "entities", "name": "PER", "start": 0, "end": 5}])
potato.annotations(item["id"])          # what is stored for you on that item
potato.next()                           # also previous() and go_to(index)
```

`save` writes the way the annotation page does. A multiselect list is the
complete answer (an empty list clears it). Span offsets are character offsets
into the item's text, `end` exclusive; spans are added, and a span passed with
`"value": None` is removed. For a text box, pass `raw={"comment:::text_box":
"..."}`.

## Admin

Admin calls need the admin key (`PotatoClient(url, api_key=...)`) or a token
whose owner has an admin role.

```python
admin = PotatoClient("http://localhost:8000", api_key=os.environ["POTATO_ADMIN_API_KEY"])
admin.overview()                        # dashboard numbers
admin.items(page=1, page_size=100)      # the instances table
admin.export("jsonl")                   # writes under the study's exports folder
admin.code_agreement(schema="codes")    # intercoder agreement per code
admin.audit_log(limit=50)               # recent admin actions
```

## Qualitative coding

```python
potato.coded_segments("codes::cost concerns", case="P01")
potato.keyword_in_context("commute")
potato.word_frequency(code="codes::cost concerns")
```

## Anything else

`request(method, path, params=..., json=...)`, `get(path, **params)` and
`post(path, json)` call any endpoint in the
[API reference](api_reference.md); the
[OpenAPI spec](machine_readable.md) lists them all. A refused request raises
`PotatoError` with `status`, `message` and the parsed `body`.

There is no TypeScript client. The OpenAPI spec
(`docs/api-reference/openapi.json`) can generate one with any OpenAPI
generator, for example
`npx @openapitools/openapi-generator-cli generate -i openapi.json -g typescript-fetch -o potato-client`.

## Related

- [API Reference](api_reference.md)
- [Personal API tokens](../auth-users/api_tokens.md)
