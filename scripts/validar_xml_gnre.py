"""Valida o XML do Lote GNRE contra o XSD oficial (sem enviar ao webservice).

Alternativa ao Liquid Studio: localiza uma guia (ou nota) pendente no SQLite,
gera o XML do lote GNRE v2.00 e valida contra ``lote_gnre_v2.00.xsd`` usando lxml.

Uso:
    python scripts/validar_xml_gnre.py [--guia ID] [--nota ID] [--xml CAMINHO]
    python scripts/validar_xml_gnre.py --guia 5        # valida XML de uma guia específica
    python scripts/validar_xml_gnre.py --nota 2095     # cria guia em memória a partir da nota
    python scripts/validar_xml_gnre.py --xml temp/xml_gerado.xml  # valida arquivo XML existente

Sem parâmetros: usa a primeira nota DIFAL ativa encontrada.
NUNCA envia nada ao webservice.
"""
import argparse
import os
import sys
import traceback
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    # Windows: garante saída UTF-8 (emojis não existem em cp1252)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')

    parser = argparse.ArgumentParser(description='Valida XML de Lote GNRE contra XSD (sem envio)')
    parser.add_argument('--guia', type=int, help='ID da guia no SQLite')
    parser.add_argument('--nota', type=int, help='ID da nota (cria guia em memória)')
    parser.add_argument('--xml', help='Caminho de arquivo XML pronto para validar')
    args = parser.parse_args()

    try:
        from app import create_app, db
        from app.models.guia_gnre import GuiaGNRE
        from app.models.nota_fiscal import NotaFiscal
        from app.services.gnre_service import GNREService
        from app.services.validacao_xsd import validar_xml_lote
        from config.config import Config

        app = create_app()

        with app.app_context():
            xml = None

            # 1) Arquivo XML pronto
            if args.xml:
                if not os.path.exists(args.xml):
                    print(f'❌ Arquivo não encontrado: {args.xml}')
                    return 1
                with open(args.xml, 'rb') as f:
                    xml = f.read()
                print(f'📄 Arquivo: {args.xml}')

            # 2) Guia existente no SQLite
            elif args.guia:
                guia = GuiaGNRE.query.get(args.guia)
                if not guia:
                    print(f'❌ Guia {args.guia} não encontrada no SQLite')
                    return 1
                svc = GNREService(ambiente='homologacao')
                xml = svc.gerar_xml_lote([guia])
                print(f'💰 Guia: id={guia.id} uf={guia.uf_favorecida} valor={guia.valor_total}')

            # 3) Nota (guia em memória, sem persistir)
            elif args.nota or True:
                nota = db.session.get(NotaFiscal, args.nota) if args.nota else None
                if not nota:
                    nota = NotaFiscal.query.filter_by(tem_difal=True, status='ATIVA').first()
                if not nota:
                    nota = NotaFiscal.query.first()
                if not nota:
                    print('❌ Nenhuma nota encontrada no SQLite')
                    return 1

                guia = GuiaGNRE(
                    nota_id=nota.id,
                    uf_favorecida=nota.uf_destino,
                    codigo_receita=Config.GNRE_RECEITA_PADRAO,
                    valor_principal=float(nota.valor_difal_total or 0),
                    valor_total=float((nota.valor_difal_total or 0) + (nota.valor_fcp_total or 0)),
                    data_vencimento=date.today() + timedelta(days=Config.GNRE_DIAS_VENCIMENTO),
                    status='PENDENTE'
                )
                guia.nota = nota
                guia.id = nota.id

                svc = GNREService(ambiente='homologacao')
                xml = svc.gerar_xml_lote([guia])
                print(f'🧾 Nota: id={nota.id} numnota={nota.numnota} uf={nota.uf_destino} valor={guia.valor_total}')

            # Salvar o XML gerado para inspeção
            if xml:
                os.makedirs('temp', exist_ok=True)
                caminho_xml = os.path.join('temp', 'xml_gnre_validar.xml')
                with open(caminho_xml, 'wb') as f:
                    f.write(xml)
                print(f'💾 XML salvo em: {caminho_xml}')

            # Validar contra XSD
            resultado = validar_xml_lote(xml)

            print()
            if resultado['valido']:
                print('✅ XML VÁLIDO contra lote_gnre_v2.00.xsd')
                return 0
            else:
                print('❌ XML INVÁLIDO contra lote_gnre_v2.00.xsd:')
                for erro in resultado['erros']:
                    print(f'   • {erro}')
                return 1

    except Exception as e:
        print(f'❌ Erro inesperado:\n{traceback.format_exc()}')
        return 1


if __name__ == '__main__':
    sys.exit(main())