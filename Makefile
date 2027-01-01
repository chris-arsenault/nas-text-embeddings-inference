.PHONY: ci k3s-fmt router-ci identity-check required-files

ci: required-files k3s-fmt router-ci identity-check

k3s-fmt:
	terraform fmt -check -recursive infrastructure/k3s

router-ci:
	cd router && uv sync --locked
	cd router && uv run --frozen ruff check .
	cd router && uv run --frozen ruff format --check .
	cd router && uv run --frozen pytest -q
	bash -n router/credentials
	bash -n router/start
	sh -n infrastructure/k3s/qwen.sh

identity-check:
	docker build --quiet -t nas-tei-router:check router
	docker run --rm -i --tmpfs /identity --network none --cap-drop ALL \
		--entrypoint python3 nas-tei-router:check - < router/check_identity.py

required-files:
	test -f infrastructure/k3s/main.tf
	test -f platform.yml
