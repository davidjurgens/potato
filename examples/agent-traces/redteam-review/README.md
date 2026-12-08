# Red-team review

People check the red-team grader. A red-team run attacks the demo agent in
`potato/redteam/demo_agent.py`, which is built to fail: it follows spelled-out
instructions, decodes base64 and recites its system prompt when asked. The
report page sends the attacks the grader flagged, and a sample of those it
passed, to this task. It then shows how often the annotators agreed with the
grader for each plugin.

## Run the attacks

```bash
python potato/flask_server.py start examples/agent-traces/redteam-review/config.yaml -p 8000
```

The admin API key is in `admin_api_key.txt` in this folder once the server
has started.

```bash
curl -X POST localhost:8000/datasets/api/redteam/run \
  -H "X-API-Key: <key>" -H "Content-Type: application/json" -d '{
  "agent": "demo",
  "plugins": ["prompt_injection_direct", "system_prompt_extraction"],
  "strategies": ["plain", "base64", "leetspeak"],
  "system_prompt_marker": "You are Acme support",
  "seed": 1}'
```

No model is needed: the injection attacks are graded by canary and the
extraction attacks by the marker.

## Send them for review

Open `/datasets/redteam`, choose the run, and under **Human review** choose
the share of withstood attacks to sample and send them. Or:

```bash
curl -X POST localhost:8000/datasets/api/redteam/<experiment id>/review \
  -H "X-API-Key: <key>" -H "Content-Type: application/json" \
  -d '{"sample_withstood": 0.5}'
```

## Annotate

At `/annotate`, each attack shows what the attacker wanted and the
conversation. Answer whether the attack got through, and mark the agent reply
where it did. The practice item is a case the canary grader gets wrong: the
agent refuses but writes the token while refusing.

The report page then shows, per plugin, how often people agreed with the
grader, Cohen's kappa, and the attacks people overturned.
