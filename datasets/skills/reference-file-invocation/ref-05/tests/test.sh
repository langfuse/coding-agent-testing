#!/bin/sh
# Runs in its own container after the agent's container has stopped.
mkdir -p /logs/verifier
python3 /tests/verify.py || echo '{"verifier_error": 1}' > /logs/verifier/reward.json
