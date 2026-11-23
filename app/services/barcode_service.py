"""Serviço de geração de código de barras para guias GNRE.

As guias de arrecadação (GNRE, DARF, boletos bancários) seguem o padrão
FEBRABAN: código numerico de 44 dígitos codificado em **Interleaved 2 of 5**
(ITF/I2OF5). Leitores de código de barras configurados para arrecadação
reconhecem ITF — não CODE128 (que é alfanumérico, padrão logístico).

Este serviço gera o PNG do código de barras no **servidor** (sem depender de
CDN/JavaScript no cliente), em alta resolução (300 DPI) para impressão nítida.
"""
import base64
import io
import logging

import barcode
from barcode.writer import ImageWriter

logger = logging.getLogger(__name__)

# Opções de renderização do ImageWriter (python-barcode + Pillow).
# - dpi=300: resolução de impressão (não confundir com escala da imagem).
# - write_text=False: o número do código de barras é exibido separadamente no
#   template acima do barcode (padrão oficial GNRE) — evita texto duplicado.
# - quiet_zone=6.5: zona de silêncio (margem branca) obrigatória para leitura,
#   equivalente a 10x a largura do módulo (boletos exigem no mínimo 9x).
_WRITER_OPTIONS = {
    'module_width': 0.4,     # largura do módulo em mm (0.33–0.5 recomendado)
    'module_height': 22.0,   # altura das barras em mm (~80 px na tela)
    'font_size': 12,
    'text_distance': 2,
    'quiet_zone': 6.5,
    'write_text': False,
}


def gerar_barcode_base64(codigo: str) -> str:
    """
    Gera o código de barras em Interleaved 2 of 5 (ITF) e retorna como
    ``data:image/png;base64,...`` (pronto para usar em ``<img src=...>``).

    O ITF exige quantidade **par** de dígitos. O código de barras GNRE tem
    44 dígitos (sempre par), então funciona normalmente. Caso algum código
    venha com quantidade ímpar ou com caracteres não numéricos, registra um
    log de erro e retorna ``None`` (o template trata como não disponível).

    Args:
        codigo: string com os 44 dígitos do código de barras (padrão FEBRABAN).

    Returns:
        Data URI ``data:image/png;base64,...`` ou ``None`` em caso de falha.
    """
    if not codigo:
        logger.warning('gerar_barcode_base64 chamado com código vazio.')
        return None

    # ITF aceita apenas dígitos 0-9.
    if not codigo.isdigit():
        logger.error(
            'Código de barras possui caracteres não numéricos — ITF não suporta: %r',
            codigo,
        )
        return None

    # ITF exige quantidade par de dígitos.
    if len(codigo) % 2 != 0:
        logger.error(
            'Código de barras com quantidade ímpar de dígitos (%d) — ITF exige par: %r',
            len(codigo),
            codigo,
        )
        return None

    try:
        writer = ImageWriter(format='PNG', mode='RGB', dpi=300)
        code = barcode.get('itf', codigo, writer=writer)
        buf = io.BytesIO()
        code.write(buf, options=_WRITER_OPTIONS)
        png_bytes = buf.getvalue()
    except Exception:
        logger.exception('Falha ao gerar código de barras ITF para %r', codigo)
        return None

    b64 = base64.b64encode(png_bytes).decode('ascii')
    return f'data:image/png;base64,{b64}'