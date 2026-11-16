HELM ?= helm
PYTHON ?= python3
CHART := charts/zecstack

.PHONY: deps test lint check package dashboard

deps:
	$(HELM) repo add prometheus-community https://prometheus-community.github.io/helm-charts
	$(HELM) repo add grafana-community https://grafana-community.github.io/helm-charts
	$(HELM) dependency build $(CHART)

test:
	$(PYTHON) -m unittest discover -s tests -p 'test_*.py' -v

lint:
	$(HELM) lint --strict $(CHART) -f examples/single-node.yaml

check: lint test

package:
	$(HELM) package $(CHART) --destination dist

dashboard:
	$(PYTHON) tools/dashboard.py $(CHART)/files/overview.json
