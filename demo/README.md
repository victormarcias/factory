# Demo

The dashboard of the factory with an invented run, as static files. The page is
the one in `src/factory/page.html`. `mock.js` replaces its server: it plays the
run of `fixtures/run.json`, pauses when the worker is blocked and goes on with
the answer. Nothing calls the network, and a reload starts the run again.

It needs Python 3.12 or later, with no packages:

```bash
python3 demo/build.py
open demo/dist/index.html
```

`.github/workflows/demo.yml` publishes `demo/dist` on GitHub Pages.
