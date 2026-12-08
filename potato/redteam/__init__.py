"""
Red-teaming a configured agent: generate attacks, run them, grade them.

Only an agent named in ``datasets.agents`` can be attacked, and a run is an
ordinary background agent experiment over a generated dataset, so it gets the
same records, retries, cost limits and review as any other run.

- ``plugins/*.yaml``: what to attack (a risk, its grader, severity and its
  identifiers in OWASP LLM Top 10, OWASP Agentic, NIST AI RMF and MITRE ATLAS)
  and the attack goals;
- ``attackers/*.yaml``: multi-turn attacker personas the simulated user plays;
- :mod:`potato.redteam.generate`: cases from plugins x strategies;
- :mod:`potato.redteam.grade`: the ``redteam_attack`` evaluator;
- :mod:`potato.redteam.report`: attack success per plugin and strategy.

Point a red-team run only at agents you own or have the owner's consent to
test, and not at production systems.
"""
