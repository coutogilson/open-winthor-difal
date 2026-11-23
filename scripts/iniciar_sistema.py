"""
Script para iniciar o sistema com scheduler
Uso: python scripts/iniciar_sistema.py
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app
from app.services.scheduler_service import SchedulerService

print("=" * 60)
print("  WinGNRE — DIFAL e FCP")
print("=" * 60)

# Criar app Flask
app = create_app()

# Iniciar scheduler
scheduler = SchedulerService(app)

print("\nSistema iniciado com sucesso!")
print("Scheduler ativo - aguardando execucoes agendadas...")
print("Acesse http://localhost:5000 para o dashboard")
print("\nPressione Ctrl+C para encerrar\n")

try:
    from waitress import serve
    serve(app, host='0.0.0.0', port=5000)
except KeyboardInterrupt:
    print("\nSistema encerrado")