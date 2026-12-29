.PHONY: check validate directory
check:
	python3 tools/check.py
	python3 -m unittest discover -s tests

validate: check directory

directory:
	claude plugin validate . --strict --profile directory
	claude plugin validate skills --strict
