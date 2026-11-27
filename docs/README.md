# docs

`assets/` holds the charts embedded in the top-level README, in light and dark
variants. `charts/make_charts.py` regenerates them; every number in it is copied
from the [`market-intel/RESEARCH.md`](../market-intel/RESEARCH.md) section named
beside it.

```bash
market-intel/.venv/bin/python docs/charts/make_charts.py
```
