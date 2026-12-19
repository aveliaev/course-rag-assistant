KT3 := design-doc/kt3
KT4 := design-doc/kt4
PYTHON ?= python3
SERVER_PYTHON ?= $(KT3)/.venv/bin/python

.PHONY: check test ios

# Быстрые проверки исходников и опубликованных метрик без API и базы данных.
check:
	$(PYTHON) scripts/check_project.py
	$(PYTHON) $(KT4)/verify.py
	$(PYTHON) $(KT4)/dashboard/build.py --check

# Серверная регрессия в окружении КТ3 с зависимостями КТ4 и PostgreSQL.
test: check
	PYTHONPATH=$(KT3)/src $(SERVER_PYTHON) -m unittest discover -s $(KT3)/tests

# Сборка и запуск чата на одном уже загруженном симуляторе iPhone.
ios:
	$(SERVER_PYTHON) app/run_chat.py
