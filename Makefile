.PHONY: check smoke report

check:
	uv run --locked ruff check
	uv run --locked ruff format --check
	uv run --locked ty check

smoke:
	uv run --locked python benchmark.py --points 128 --zones 12 --threads 1 --trials 2 --warmups 1

report:
	@tmp=$$(mktemp -d .benchmark-report.XXXXXX) && \
	trap 'rm -rf "$$tmp"' EXIT && \
	uv run --locked python benchmark.py --storage matrix --format markdown > "$$tmp/results" && \
	awk -v report="$$tmp/results" \
		'/^<!-- benchmark:start -->$$/ { print; print ""; while ((getline line < report) > 0) print line; close(report); print ""; skip=1; next } \
		/^<!-- benchmark:end -->$$/ { skip=0 } !skip' README.md > "$$tmp/readme" && \
	mv "$$tmp/readme" README.md
