.PHONY: ci k3s-fmt required-files

ci: k3s-fmt required-files

k3s-fmt:
	terraform fmt -check -recursive infrastructure/k3s

required-files:
	test -f infrastructure/k3s/main.tf
	test -f platform.yml
