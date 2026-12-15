.PHONY: check smoke report range

check:
	uv run --locked ruff check
	uv run --locked ruff format --check
	uv run --locked ty check

smoke:
	uv run --locked python benchmark.py --points 128 --zones 12 --threads 1 --trials 2 --warmups 1

range:
	uv run --locked python range_benchmark.py

report:
	uv run --locked python benchmark.py --update-readme
