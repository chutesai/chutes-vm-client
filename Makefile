# make bundle: rebuild the bundle into $(OUT) from the sources release.json pins.
# make repro: two builds in new directories, compared byte for byte.
# make verify ZIP=FILE: rebuild and compare a downloaded bundle with it.
# make release: the bundle, the self-contained archives (standalone.json) and SHA256SUMS into $(OUT)/release.
# make release-repro: make release twice in new directories, every file compared byte for byte.
# make install-pins: set install.sh's version and SHA-256 values from $(OUT)/release.
# make test: the unit tests, from the hash-pinned requirements-test.txt.
# The SDK and chutes-attest sources are the submodules under external/ (git clone --recursive).
PYTHON ?= python3.12
CACHE ?= cache
WORK ?= work
OUT ?= out
BUNDLE = chutes-vms-program-cli.zip

.PHONY: bundle repro verify verify-args release release-repro install-pins test clean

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

# One release build into $(OUT)/$(NAME) with its work in $(WORK)/$(NAME): the bundle, every
# target's archive (and the run of this host's), install.sh, and SHA256SUMS over them.
define release_build
	rm -rf $(WORK)/$(1) $(OUT)/$(1)
	$(PYTHON) recipe.py bundle --cache $(CACHE) --work $(WORK)/$(1)/bundle --out $(OUT)/$(1)
	$(PYTHON) standalone.py build --bundle $(OUT)/$(1)/$(BUNDLE) --cache $(CACHE) --work $(WORK)/$(1)/standalone --out $(OUT)/$(1)
	cp install.sh $(OUT)/$(1)/install.sh
	$(PYTHON) standalone.py sums $(OUT)/$(1)
endef

release:
	$(call release_build,release)

release-repro:
	$(call release_build,release-a)
	$(call release_build,release-b)
	diff -r $(OUT)/release-a $(OUT)/release-b
	@echo "release-a and release-b are equal, byte for byte"

install-pins:
	$(PYTHON) standalone.py pins --install-sh install.sh --write $(OUT)/release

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
