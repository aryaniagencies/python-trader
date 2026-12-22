"""ACCOUNT CONFIG (no secrets here). Edit, then redeploy.

id      : short code, A-Z 0-9 _ only. Keys in config/secrets.json must match it.
role    : "parent" or "child" (decides which dropdown it appears in)
user_id : Zerodha client ID. Login is rejected if a different account signs in.
"""

ACCOUNTS = [
    {"id": "PARENT1", "name": "Main Account", "role": "parent", "user_id": "AB1234"},
    {"id": "CHILD1", "name": "Family Member 1", "role": "child", "user_id": "CD5678"},
    {"id": "CHILD2", "name": "Family Member 2", "role": "child", "user_id": "EF9012"},
]

# Fat-finger guard: most lots allowed per account in one click.
MAX_LOTS = 50
