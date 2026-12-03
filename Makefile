# make bundle: rebuild the bundle into $(OUT) from the sources release.json pins.
# make repro: two builds in new directories, compared byte for byte.
# make verify ZIP=FILE: rebuild and compare a downloaded bundle with it.
# make test: the unit tests, from the hash-pinned requirements-test.txt.
# The SDK and chutes-attest sources are the submodules under external/ (git clone --recursive).
PYTHON ?= python3.12
CACHE ?= cache
WORK ?= work
OUT ?= out
BUNDLE = chutes-vms-program-cli.zip

.PHONY: bundle repro verify verify-args test clean

bundle:
	rm -rf $(WORK)/bundle
	$(PYTHON) recipe.py bundle --cache $(CACHE) --work $(WORK)/bundle --out $(OUT)

repro:
	rm -rf $(WORK)/repro-a $(WORK)/repro-b $(OUT)/repro-a $(OUT)/repro-b
	$(PYTHON) recipe.py bundle --cache $(CACHE) --work $(WORK)/repro-a --out $(OUT)/repro-a
	$(PYTHON) recipe.py bundle --cache $(CACHE) --work $(WORK)/repro-b --out $(OUT)/repro-b
	$(PYTHON) recipe.py compare $(OUT)/repro-a/$(BUNDLE) $(OUT)/repro-b/$(BUNDLE)
	cmp $(OUT)/repro-a/chutes-vms-program-cli.json $(OUT)/repro-b/chutes-vms-program-cli.json

verify-args:
	@test -n "$(ZIP)" || { echo "usage: make verify ZIP=path/to/$(BUNDLE)" >&2; exit 2; }
	@test -f "$(ZIP)" || { echo "$(ZIP) is not a file" >&2; exit 2; }

verify: verify-args bundle
	$(PYTHON) recipe.py compare "$(ZIP)" $(OUT)/$(BUNDLE)

$(WORK)/test-venv/.installed: requirements-test.txt
	rm -rf $(WORK)/test-venv
	$(PYTHON) -m venv $(WORK)/test-venv
	$(WORK)/test-venv/bin/python -m pip install --quiet --disable-pip-version-check --no-index \
		--require-hashes --only-binary=:all: --no-deps -r requirements-test.txt
	touch $@

test: $(WORK)/test-venv/.installed
	PYTHONDONTWRITEBYTECODE=1 $(WORK)/test-venv/bin/python -m pytest -p no:cacheprovider -q tests

clean:
	rm -rf $(WORK) $(OUT)
