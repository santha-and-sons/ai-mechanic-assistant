.PHONY: setup up down logs status test

# Legacy Kotaemon demo. Run from this folder; secrets stay in the repo-root .env.
COMPOSE = docker compose --env-file ../../.env

setup:
	@test -f ../../.env || cp ../../.env.example ../../.env
	@echo "Edit ../../.env and set OPENAI_API_KEY, then run: make up"

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f app

status:
	$(COMPOSE) ps

test:
	@curl --fail --silent --show-error http://127.0.0.1:$${APP_PORT:-7860}/ >/dev/null
	@echo "AI Mechanic Assistant demo is responding"
