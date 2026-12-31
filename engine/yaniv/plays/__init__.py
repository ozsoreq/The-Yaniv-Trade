"""The two strategies of Mock: one trades within the day, one buys at the close and sells at the next open.

    prices.py    ten years of daily prices of a few thousand stocks
    minutes.py   prices inside the day of the funds that the day strategy trades
    features.py  what is known about each stock on the evening of a day
    ranker.py    the model that ranks the thousand most traded stocks every evening
    night.py     the night strategy on past days, each year with a model that knew only the years before
    calm.py      how much of the money it uses while the market is wild
    trend.py     the rules of the day strategy
    ideas.py     signals that the learning invents, and how good a change must be to be believed
    lab.py       the loop that tries changes, watches them on new days and takes over what holds
    learn.py     all learning of a night, in a process of its own
    nightly.py   collects the newest prices every evening and starts it
    tonight.py   ranks the stocks shortly before the close
    account.py   the pretend money and its trades
    runner.py    trades both strategies in Mock at the right time
    replay.py    what both did on any past days, for the Test screen
    show.py      the numbers of both, for the screens and as a log
    version.py   changes when a model or a record made by older code no longer fits
"""
