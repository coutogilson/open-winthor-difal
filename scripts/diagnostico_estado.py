"""Diagnóstico do estado atual do banco (guias, notas, modo de operação)."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app

app = create_app()

with app.app_context():
    from app.models.guia_gnre import GuiaGNRE
    from app.models.nota_fiscal import NotaFiscal
    from app.services.modo_operacao import GerenciadorModo
    from app.models.configuracao import FilialDados

    m = GerenciadorModo()
    print('MODO:', m.modo_atual)
    print('AMBIENTE:', m.get_ambiente())

    print('\n=== GUIAS ===')
    for g in GuiaGNRE.query.order_by(GuiaGNRE.id).all():
        nota = g.nota
        print(
            f'  id={g.id} nota_id={g.nota_id} nota={nota.numnota if nota else "-"} '
            f'uf={g.uf_favorecida} status={g.status} recibo={g.recibo_lote or "-"} '
            f'msg={(g.mensagem_erro or "-")[:80]}'
        )

    print('\n=== NOTAS (primeiras 15) ===')
    for n in NotaFiscal.query.order_by(NotaFiscal.id).limit(15).all():
        print(
            f'  id={n.id} numnota={n.numnota} codfilial={n.codfilial} '
            f'uf={n.uf_destino} chave_nfe={n.chave_nfe or "-"} '
            f'chave_cte={n.chave_cte or "-"} tem_difal={n.tem_difal} status={n.status}'
        )

    print('\n=== FILIAIS DADOS (cache) ===')
    for f in FilialDados.query.all():
        print(
            f'  codfilial={f.codfilial} razao={f.razao_social} cnpj={f.cnpj} '
            f'uf={f.uf} cep={f.cep or "-"}'
        )
