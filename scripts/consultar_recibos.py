"""Consulta recibos específicos no portal GNRE (homologação) e mostra o resultado completo."""
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app

app = create_app()

RECIBOS = ['26000000025022', '26000000025023']  # PR (id=2), SE (id=4)

with app.app_context():
    from app.services.gnre_service import GNREService

    gnre = GNREService('homologacao')

    for recibo in RECIBOS:
        print(f"\n{'='*70}")
        print(f"RECIBO {recibo}")
        print('='*70)
        try:
            resultado = gnre.consultar_resultado_lote(recibo)
            if not resultado:
                print('  SEM RESULTADO (lote ainda processando?)')
                continue
            print(f"  situacaoProcess: {resultado.get('situacao')} - {resultado.get('descricao')}")
            for g in resultado.get('guias', []):
                sit = g.get('situacao_guia')
                print(f"  guia: situacaoGuia={sit}")
                print(f"    codigoBarras: {g.get('codigo_barras')}")
                print(f"    linhaDigitavel: {g.get('linha_digitavel')}")
                for m in g.get('motivos', []):
                    print(f"    motivo: {m.get('codigo')} | {m.get('campo')} | {m.get('descricao')}")
        except Exception as e:
            print(f"  ERRO: {str(e)[:300]}")