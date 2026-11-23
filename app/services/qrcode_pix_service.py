"""Serviço de geração de QR Code PIX para guias GNRE.

O portal GNRE devolve (quando a UF emite PIX) o payload do copia-e-cola PIX
(ex.: ``00020126580014br.gov.bcb.pix...``). Este serviço converte esse payload
em um PNG de QR Code no servidor (sem CDN/JS no cliente), em alta resolução
para impressão nítida — seguindo o mesmo padrão do ``barcode_service``.
"""
import base64
import io
import logging

import qrcode
from qrcode.constants import ERROR_CORRECT_M

logger = logging.getLogger(__name__)

# Tamanho mínimo em pixels da imagem do QR gerada (alta resolução p/ impressão).
_QR_SIZE = 260


def gerar_qrcode_pix_base64(payload):
    """Gera o QR Code PIX (PNG) e retorna data:image/png;base64,... ou None."""
    if not payload:
        logger.warning('gerar_qrcode_pix_base64 chamado com payload vazio.')
        return None

    try:
        qr = qrcode.QRCode(
            version=None,
            error_correction=ERROR_CORRECT_M,
            box_size=8,
            border=3,
        )
        qr.add_data(payload)
        qr.make(fit=True)

        img = qr.make_image(fill_color='black', back_color='white')
        if img.size[0] < _QR_SIZE:
            img = img.resize((_QR_SIZE, _QR_SIZE))

        buf = io.BytesIO()
        img.save(buf, format='PNG')
        png_bytes = buf.getvalue()
    except Exception:
        logger.exception('Falha ao gerar QR Code PIX (payload oculto no log).')
        return None

    b64 = base64.b64encode(png_bytes).decode('ascii')
    return f'data:image/png;base64,{b64}'