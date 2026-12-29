"""Every number a gate or the weekly re-tuning is judged by, with the reason for it.

Loosening one of these makes real money easier to reach on luck alone.
"""

# -- Gate 1, prices
GAP_S = 60  # the ten stocks are quoted many times a second, so a silent minute is missing data

# -- Gate 2, past prices
GATE_TRADES = 500  # from the design document, over all days traded with weights fitted earlier
GATE_UNSEEN_DAYS = 60  # from the design document
MAX_COMBINATIONS = 20  # from the design document: with enough tries, one always looks good
UNSEEN_T = 2.0  # average daily profit in units of its own uncertainty. Luck alone reaches 2 about once in 40 tries.
UNSEEN_TRADES = 100  # with fewer trades on the unseen days, a few lucky ones decide the result
SAME_DECISIONS = 0.9  # doubled costs must be charged on the same trades, not avoided by skipping them
NEW_DAYS_FOR_REPEAT = 20  # days that were looked at once are no longer unseen
# Longest normal wait between two reports of a kind, in calendar days, with some room. A longer one means the
# calendar has a hole. The jobs report has the most room because the autumn 2025 shutdown left 76 days without one.
MAX_DAYS_BETWEEN = {"fed": 70, "cpi": 56, "jobs": 80, "earnings": 110}

# -- Gate 4, paper
TRIAL_DAYS = 20  # from the design document
TRIAL_TRADES = 20  # days without trades show nothing about fills
MATCH_S = 5  # the same decision, a few seconds apart because live prices arrive a little differently
MATCH_SHARE = 0.8  # unrelated trades can add up to the same total, so the trades themselves must match
MATCH_PROFIT_PCT = 0.25  # largest difference in profit on the matched trades, in % of the account

# -- Gate 5, small live trial
SMALL_LIVE_USD = 750.0
MAX_COST_RATIO = 1.25

# -- Weekly re-tuning, from the command line and in the coach
RETUNE_T = 1.5  # new weights must win day by day, not through one good day
RETUNE_TRADES = 20

# -- The coach
COACH_T = 2.0  # on unseen days, like gate 2. The coach looks every week, so it needs more than one good week of luck
COACH_MODEL_T = 2.0  # what the other kind of model needs to replace the one in use. On little data trees mostly learn noise
COACH_SHARED_T = 1.0  # only decides what is tried next; the unseen days decide what is proposed
COACH_OWN_T = 3.0  # about 160 comparisons of single stocks are made in one run. At 2, several would win by luck
COACH_OWN_TRADES = 20

# -- The low-risk and high-risk modes
TRADES_A_DAY = 35  # the owner's goal: at least 100 trades in a test of three days. High risk aims for it
LOW_TRADES_A_DAY = 5  # low risk only takes trades that should pay for themselves. With fewer, a few lucky ones decide the result
PAPER_TRADES = 10  # a day, on which the versions of the model are compared. The same number for each, so none wins by trading less
