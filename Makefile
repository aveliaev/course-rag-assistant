PYTHON ?= python3
SERVER_PYTHON ?= kt3/.venv/bin/python

.PHONY: check test ios ios-tools

# Быстрые проверки исходников и опубликованных метрик без API и базы данных.
check:
	$(PYTHON) scripts/check_project.py
	$(PYTHON) kt4/verify.py
	$(PYTHON) kt4/dashboard/build.py --check

# Серверная регрессия в окружении КТ3 с зависимостями КТ4 и PostgreSQL.
test: check
	PYTHONPATH=kt3/src $(SERVER_PYTHON) -m unittest discover -s kt3/tests

# Сборка и запуск чата на одном уже загруженном симуляторе iPhone.
ios:
	$(SERVER_PYTHON) app/run_chat.py

# Локальные действия с PostgreSQL без индекса Qdrant и ключа GigaChat.
ios-tools:
	$(SERVER_PYTHON) app/run_chat.py --tools-only
