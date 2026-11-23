import os

from app import create_app
from app.services.scheduler_service import SchedulerService

app = create_app()

# Inicia o scheduler APENAS no processo FILHO do reloader do Flask
# (WERKZEUG_RUN_MAIN='true'). O processo pai (que observa mudanças e
# relança o app) NÃO deve iniciar o scheduler, senão teríamos DUAS
# instâncias do BackgroundScheduler executando os mesmos jobs (disputa
# de banco SQLite, duplicidade de emissão/lançamento).
#
# CORREÇÃO (18/08/2026): o run.py não inicializava o SchedulerService,
# então o botão "Processamento Automático" retornava "Scheduler não
# inicializado" e o job recorrente (que executa a reconciliação PCLANC
# e marca as guias como PAGA) nunca rodava em desenvolvimento.
if os.environ.get('WERKZEUG_RUN_MAIN') == 'true':
    try:
        scheduler = SchedulerService(app)
        print("Scheduler APScheduler iniciado (processo filho do reloader).")
    except Exception as e:
        print(f"AVISO: falha ao iniciar o scheduler: {e}")

if __name__ == '__main__':
    # ============================================================
    # DESENVOLVIMENTO (debug=True usa reloader — processo pai + filho)
    # ============================================================
    # ATENÇÃO (Windows): o reloader faz o processo antigo manter os
    # arquivos de log abertos durante o shutdown. O logger_setup.py
    # agora usa SafeTimedRotatingFileHandler, que tolera a falha de
    # rotação (PermissionError WinError 32) sem derrubar a aplicação.
    #
    # Se o erro "O arquivo já está sendo usado por outro processo"
    # persistir no log de rotação, basta reiniciar o servidor uma vez
    # (CTRL+C e python run.py) — o processo órfão é encerrado.
    #
    # OBS: alterações em Python sob app/ disparam reload automático
    # (watchdog). Mudanças em arquivos da biblioteca padrão (ex.:
    # C:\Program Files\Python313\Lib\logging\handlers.py) NÃO devem
    # ocorrer — evite editar arquivos do Python instalado.
    app.run(host='0.0.0.0', port=5000, debug=True)

    # ============================================================
    # PRODUÇÃO (descomentar quando pronto):
    # ============================================================
    # O servidor Waitress NÃO usa reloader — uma única thread pool.
    # Isso elimina a disputa de arquivos de log entre processos.
    # from waitress import serve
    # serve(app, host='0.0.0.0', port=5000)
