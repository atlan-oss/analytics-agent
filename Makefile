PLUGIN = plugins/analytics-agent

.PHONY: check validate
check:
	python3 tools/check.py
	python3 -m unittest discover -s tests

validate: check
	claude plugin validate . --strict
	claude plugin validate $(PLUGIN) --strict --profile directory
	claude plugin validate $(PLUGIN)/skills --strict
