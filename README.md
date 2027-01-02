# JJ Apps

The code behind [jamesapplewhite.com](https://www.jamesapplewhite.com): a Flask site that is the front end for my data projects, plus a growing set of word game solvers I build for fun.

[Live site](https://www.jamesapplewhite.com) | [LinkedIn](https://www.linkedin.com/in/j-applewhite/) | [MTG price bot on Bluesky](https://bsky.app/profile/mtgprices.bsky.social)

## About

I'm a data analyst working toward data engineering, and casual data science liker. A pipeline that ends as a few database tables nobody sees isn't much fun, so this site is where my backend projects show up: scheduled jobs load the data, and these pages put it in front of people.

The web app itself is a hobby. I'm not trying to become a software engineer, I just enjoy building the place where the data lands. The first page this site deployed, in October 2022, was a Wordle solver, and the solvers have kept coming since.

Building tools for people I'll never meet has convinced me that UX matters. Nobody is there to walk them through it, so the page itself has to show how it works, without a wall of instructions, and it has to be easy to use. My shorthand when I build is "1 click is unfortunate, 2 clicks is a tragedy." It's an exaggeration, but it keeps me honest about friction.

## Data projects

### Magic: The Gathering price tracker

[Price page](https://www.jamesapplewhite.com/mtg) | [Pipeline repo](https://github.com/applewjr/mtg-prices) | [Streamlit dashboard](https://mtg-price-dashboard.streamlit.app)

A daily AWS pipeline tracks prices for about 100K cards and has built up 30M+ price records, for under $1 a month.

- **Ingest:** EventBridge starts a Step Functions workflow every morning. Lambda functions pull Scryfall's bulk card data and convert it to Parquet.
- **Store:** Apache Iceberg tables on S3, queried with Athena. Moving from DynamoDB to Athena cut costs by more than 90%. Snowpipe loads the same data into Snowflake for queries across a card's full history, key files replicate to a backup region, and SNS reports on each run.
- **Serve:** CloudFront publishes a fresh CSV each day. This site reads it for the price page (the biggest risers and fallers), a scheduled job in this repo posts the day's outliers to Bluesky, and the Streamlit dashboard queries Snowflake for set-level trends.

### YouTube Trending

[Trending page](https://www.jamesapplewhite.com/youtube_trending)

A daily job pulls trending videos from the YouTube Data API into MySQL (it began as a web scraper). The page shows today's top videos and channels, the biggest climbers, and 30-day trends by category.

### Espresso optimizer (private)

A personal tool for dialing in espresso. I log each shot on a phone-first page, and a small Gaussian process model, written in plain NumPy, recommends the settings for the next one: grind, dose, yield, water temperature and pressure profile. It weighs what has scored well against what hasn't been tried much, inside fixed limits. Charts show how taste is trending and which settings it goes with. The tool sits behind a password and isn't linked here.

### Site analytics and monitoring

The site is also its own data source.

- **Visit logging:** page views go onto an in-memory queue, and a background thread writes them to MySQL in batches, so a slow database never slows a page down.
- **Dashboards:** SQL views in [mysql_views/dashboard/](mysql_views/dashboard/) feed a password-protected ops dashboard whose panels are defined in one YAML file. A digest email twice a day carries the health checks, page timings, storage and what players sent.
- **Monitoring:** hourly health checks, also defined in YAML, cover data freshness, database health, and page responses. A problem prints an alert line that Papertrail turns into a notification, and a heartbeat line raises an alert if the checks themselves stop running. Scheduled jobs run through a wrapper that turns a failure into an alert. Details are in [monitoring/README.md](monitoring/README.md).

### Crowd-sourced word lists

No dictionary matches every game exactly, so several solvers learn from their players. Players can flag a word a game rejected or suggest one it accepted, and once enough different players agree, that game's word list changes. Each game keeps its own list, and every vote is logged so the rules can be checked against real history. Players' entries also build each day's board, so later visitors can load today's puzzle instead of typing it in.

## Game solvers

These are the hobby part of the hobby.

| Solver | What it does |
|---|---|
| [Wordle](https://www.jamesapplewhite.com/wordle) | Best next guesses from your clues, ranked by information gain (entropy) with a word popularity prior |
| [Antiwordle](https://www.jamesapplewhite.com/antiwordle) | Guesses that keep you alive as long as possible without hitting the answer |
| [Quordle & Sequence](https://www.jamesapplewhite.com/quordle) | Four Wordle boards at once, plus Sequence mode, where the boards open one at a time |
| [Blossom](https://www.jamesapplewhite.com/blossom) | The highest-scoring words for the petal puzzle |
| [Smush](https://www.jamesapplewhite.com/smush) | Ranks every word by points, tracks letter wear as you play, and plans the endgame |
| [Ribbit](https://www.jamesapplewhite.com/ribbit) | Rebuild the 4x4 board and trace every word through it, longest first |
| [Guess The Phrase](https://www.jamesapplewhite.com/guess_the_phrase) | Spoiler-free hints for the daily phrase, one letter at a time, from a bank of 660K+ phrases built from Wikidata, Wiktionary, and WordNet |
| [Chainle](https://www.jamesapplewhite.com/chainle) | The word that links your clues, found with ConceptNet Numberbatch word vectors and WordNet, with a hint before the answer |
| [Circuits](https://www.jamesapplewhite.com/circuits) | Fills every box of the compound-word grid at once, from 1.3M word pairs counted in Wikipedia and word lists, with hints first and how sure it is about each box |
| [Typeshift](https://www.jamesapplewhite.com/typeshift) | Every word that fits the columns, and the fewest words that use every letter, found with a set-cover search, with a hint for each letter left first |
| [4x3](https://www.jamesapplewhite.com/4x3) | Scores all 945 ways to pick the hub and pair the other eight words, from Numberbatch word vectors, WordNet and Wikipedia word pairs, with hints first and how sure it is of each group; tunes itself on the answers entered by hand |
| [4x6](https://www.jamesapplewhite.com/4x6) | Sorts the board in the fewest possible moves, found exactly with an A* search, with hints first and what each choice does to the score |
| [Firsts](https://www.jamesapplewhite.com/firsts) | Traces every word that fits each clue's length on the hex board from its green tiles, ranks them by the clue with WordNet definitions and Numberbatch word vectors, and narrows the last clues to the tiles left, with hints first |
| [Cube Clear](https://www.jamesapplewhite.com/cube_clear) | The fewest words that clear the whole grid, found with a beam search and then an exact search that proves no shorter route exists when it can, with hints for the next word first |
| [SpellTower](https://www.jamesapplewhite.com/spelltower) | A high-scoring route through the 117-tile tower, found with a beam search that keeps the most promising boards after each word and traces every word on them at once in NumPy, with hints for the next word first |
| [Bongo](https://www.jamesapplewhite.com/bongo) | The highest-scoring five words and bonus word for the day's 25 tiles and wild. Each letter gets a price that makes the five rows independent (a Lagrangian bound), then an exact search over what the bound leaves open usually proves the board is the best in about a second, with hints row by row first |
| [Connections](https://www.jamesapplewhite.com/connections) | Counts all 2.6 million ways to split the sixteen words into four groups exactly, by dynamic programming over subsets, scoring each group from Numberbatch word vectors, WordNet, Wikipedia word pairs and sound-alikes; keeps every guess the player marks right or wrong and works out the rest again |
| [Strands](https://www.jamesapplewhite.com/strands) | Traces every word and phrase on the 6x8 grid, ranks the possible spangrams against the theme with Numberbatch word vectors, and finds the exact cover of all 48 letters with a bounded search, allowing one word no list knows; hints step by step, and the common words that earn the game's own hints |
| [Waffle](https://www.jamesapplewhite.com/waffle) | Finds every grid of six words that fits the board's letters and colors with a depth-first search over each slot's candidates, then the fewest swaps to reach it, exact even with repeated letters, by splitting the tiles into the most cycles; hints word by word, and the swaps one at a time |
| [Semantle](https://www.jamesapplewhite.com/semantle) | Names the secret word from two of your guesses and their scores, by matching every word's word2vec similarity to them, with closer words and letter hints first |
| [Contexto](https://www.jamesapplewhite.com/contexto) | Suggests the next words to try from your guesses and their positions, by fitting every candidate's GloVe neighbour ranks to them with a robust loss; once players reach #1, today's word with hints first |
| [Weaver](https://www.jamesapplewhite.com/weaver) | The fewest-moves word ladder from the start word to the end word, found with a breadth-first search over SCOWL's 4- and 5-letter words; among the shortest ladders, the one whose rarest word is the most common, with hints rung by rung first. Players partway up can climb from the word they're on |
| [Wordiply](https://www.jamesapplewhite.com/wordiply) | The longest words containing a given starter |
| [Last Letter Helper](https://www.jamesapplewhite.com/fixer) | Words that contain specific letters |

## Tech stack

- **Web:** Python, Flask, Jinja, gunicorn, plain HTML, CSS, and JavaScript
- **Data:** MySQL (JawsDB), pandas, NumPy
- **Modeling:** NumPy, matplotlib
- **MTG pipeline:** AWS (EventBridge, Step Functions, Lambda, S3, Athena, Iceberg, CloudFront, SNS), Snowflake, Streamlit
- **APIs:** YouTube Data API, Scryfall, Bluesky
- **Ops:** Heroku and Heroku Scheduler, GitHub Actions, Papertrail

## Repo layout

| Path | What's there |
|---|---|
| `app.py`, `config.py`, `extensions.py`, `data.py`, `helpers.py` | App setup, config, database access, caching, logging, shared data and helpers |
| `routes/` | Flask blueprints, one per area of the site |
| `functions/` | Solver and analysis logic |
| `crowd.py` | Shared crowd word-voting logic |
| `templates/` | Jinja pages |
| `scheduled_tasks_*/` | Scheduled jobs: MTG Bluesky posts, YouTube loads, daily solve counts to Redis |
| `monitoring/` | Health checks, alerts, job wrapper, daily digest |
| `mysql_tables/`, `mysql_views/` | Table changes and dashboard views |
| `datasets/` | Word lists, phrase, Chainle and Circuits data, dashboard and health check YAML |
| `scripts/` | Offline data builds, backtests, and evaluations |
| `tests/` | pytest suite (`pytest`); `tests/browser/` runs every page in Chrome and only when named (`pytest tests/browser --no-cov`). Add `-n 4` to either to run four tests at a time, as CI does |
| `_archived_scheduled_tasks_*/` | Retired jobs (Riot Games, Spotify, a Twitter bot, web scraping), kept for reference |

## Licensing

The code is MIT licensed ([LICENSE](LICENSE)). Seven sets of data files in `datasets/` are not, and carry their sources' licences instead:

- The Guess The Phrase files (`phrase_*`): CC BY-SA 4.0, CC BY 4.0, and the WordNet 3.0 licence, listed in [datasets/PHRASE_BANK.md](datasets/PHRASE_BANK.md).
- The Chainle solver's `chainle_data.npz`: CC BY-SA 4.0 and the WordNet 3.0 licence, listed in [datasets/CHAINLE_DATA.md](datasets/CHAINLE_DATA.md).
- The Circuits solver's `circuits_data.npz`: CC BY-SA 4.0 and the WordNet 3.0 licence, listed in [datasets/CIRCUITS_DATA.md](datasets/CIRCUITS_DATA.md).
- The Firsts solver's `firsts_data.npz`: CC BY-SA 4.0 and the WordNet 3.0 licence, listed in [datasets/FIRSTS_DATA.md](datasets/FIRSTS_DATA.md).
- The Semantle solver's `semantle_vectors.npy` (Apache License 2.0, from word2vec) and `semantle_words.npz` (CC BY-SA 4.0), listed in [datasets/SEMANTLE_DATA.md](datasets/SEMANTLE_DATA.md).
- The Contexto solver's `contexto_vectors.npy` (from GloVe, Public Domain Dedication and License) and `contexto_words.npz` (CC BY-SA 4.0), listed in [datasets/CONTEXTO_DATA.md](datasets/CONTEXTO_DATA.md).
- The Weaver solver's `weaver_words.txt`, from SCOWL (Copyright 2000-2018 by Kevin Atkinson, under its permission notice in [datasets/licenses/SCOWL-Copyright.txt](datasets/licenses/SCOWL-Copyright.txt)), listed in [datasets/WEAVER_DATA.md](datasets/WEAVER_DATA.md).
- The Bongo solver's `bongo_common.txt`, from SCOWL too, under the same notice, listed in [datasets/BONGO_DATA.md](datasets/BONGO_DATA.md).
