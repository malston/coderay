# Crawl

Point Crawl at a repository and a language model reads the parts that matter. You get a report in HTML and Markdown that explains how the code works, what the system runs on, or why the product exists. Eight analyses each read the repository for a different question.

## The eight analyses

| Command                | What you get                                                                         |
| ---------------------- | ------------------------------------------------------------------------------------ |
| `crawl tour`           | A multi-chapter tour of one codebase's abstractions, in one of four styles           |
| `crawl backend`        | One request followed through the six layers of a server-side backend                 |
| `crawl architecture`   | The system map: what a repository runs, what it rents, and the wires between them    |
| `crawl interfaces`     | The API surface grouped by feature, with one endpoint drawn message by message       |
| `crawl schema`         | The database schema read as a map of the business, and the migrations that shaped it |
| `crawl git-history`    | The product's story read out of the commit log, eras and killed features included    |
| `crawl product-intent` | The problem the product solves, for whom, and against what, read from the source     |
| `crawl rules`          | The business rules in the code as Given/When/Then cards, each cited to its lines     |

[docs/analyses.md](docs/analyses.md) says what each one reads, expects and misses, and [Which analysis do I want?](docs/analyses.md#which-analysis-do-i-want) helps you choose.

## Install and first run

Crawl needs Python 3.11 or newer. From a checkout of this repository:

```bash
pip install -e .            # or: pip install -e ".[openai,gemini]" for those providers
cp .env.example .env        # then fill in one API key

crawl estimate-token-usage tour path/to/repo   # what a run would read and cost
crawl tour path/to/repo                        # the run itself
```

Put one key in `.env`, for Anthropic, OpenAI or Gemini. Crawl reads `.env` from the folder you run it in, and the report lands in `output/` under that same folder. `make install-global` puts `crawl` on your `PATH`, and [CONTRIBUTING.md](CONTRIBUTING.md#setup) lists the other ways to run it.

## What a run costs

`crawl estimate-token-usage <analysis> path/to/repo` sizes a run before you pay for it. By default it needs no key and no network, and it writes nothing. It prints a cost range whose high end is a worst case. A real run ends with what it cost. [docs/estimate-token-usage.md](docs/estimate-token-usage.md) explains the report and how to send more or less of the code.

## What leaves your machine

- A run sends repository text to the model provider you chose. `manifest.json` in the report folder names the files or commits.
- Files that git ignores and files named like credentials are left out. `architecture` reads two kinds of them on purpose: `.env` files, for the names of the variables and never the values, and `.tfvars` files, with the secrets it recognizes blanked.
- Keys and tokens in a format crawl recognizes are blanked in every analysis.
- Ordinary passwords are blanked by the name of their setting, and only in the config files that crawl knows. In any other file, an ordinary password can still be sent.

Neither kind of blanking catches everything, so treat what is sent as sensitive. [A note on what leaves your machine](docs/analyses.md#a-note-on-what-leaves-your-machine) has the details.

## What you get

```text
output/nanochat-beginner-tutorial-tour/
├── index.md            # summary, architecture diagram and chapter links
├── index.html          # the same, ready for a browser
├── 01_tokenizer.md     # plus 01_tokenizer.html
├── 02_gpt.md           # plus 02_gpt.html
├── ...
├── manifest.json       # which files the prompts carried, and which model
└── run.log             # what ran, and what it cost
```

Open `index.html` in a browser for highlighted code, Mermaid diagrams and a dark mode that follows your system.

## More

- [docs/analyses.md](docs/analyses.md): what each analysis reads and renders, its limits, and the tour's styles
- [docs/configuration.md](docs/configuration.md): every setting and every flag
- [docs/output.md](docs/output.md): what crawl writes and where, and what a run that stops leaves behind
- [docs/estimate-token-usage.md](docs/estimate-token-usage.md): what a run would read and cost, and price overrides
- [docs/prompt-anatomy.md](docs/prompt-anatomy.md): what each prompt sends to the model
- [CONTRIBUTING.md](CONTRIBUTING.md): setup, tests, conventions, CI and how work is tracked
