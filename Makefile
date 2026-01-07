# Transcription System - Makefile

.PHONY: build up down logs shell clean

# Build Docker image
build:
	docker compose build

# Start orchestrator
up:
	docker compose up -d

# Stop orchestrator
down:
	docker compose down

# View logs
logs:
	docker compose logs -f orchestrator

# Shell into container
shell:
	docker compose exec orchestrator /bin/bash

# Clean up
clean:
	docker compose down -v --rmi local

# Rebuild and start
rebuild: build up

# Check orchestrator health
health:
	@curl -s http://localhost:8080/api/health | python3 -m json.tool || echo "Orchestrator not running"

# Check whisper server health (edit IP as needed)
whisper-health:
	@curl -s http://192.168.1.XXX:9000/health | python3 -m json.tool || echo "Whisper server not reachable"
