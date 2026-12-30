"""ACCOUNT CONFIG (no secrets here). Edit, then redeploy.

id      : short code, A-Z 0-9 _ only. Keys in config/secrets.json must match it.
role    : "parent" or "child" (decides which dropdown it appears in)
user_id : Zerodha client ID. Login is rejected if a different account signs in.
"""

ACCOUNTS = [
    {"id": "PARENT1", "name": "Rama Subrahmanyam", "role": "parent", "user_id": "OH0093"},
    {"id": "CHILD1", "name": "Vishnu Priya Kalluri", "role": "child", "user_id": "AT7409"},
]

# Fat-finger guard: most lots allowed per account in one click.
MAX_LOTS = 100
AUTOSLICE_MIN_QTY = 1000
