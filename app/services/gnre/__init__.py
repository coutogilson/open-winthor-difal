"""Pacote de integradores GNRE por UF.

Factory ``obter_integrador(uf, receita)`` escolhe a implementação correta
com base no perfil declarativo ``config/gnre_uf/<receita>/<UF>.json``:

- ``integracao: "pclanc"`` (SP/ES hoje) → ``IntegradorPclanc`` (stub);
- demais UFs → ``IntegradorGnreNacional`` (portal nacional SOAP).

Ex.::

    from app.services.gnre import obter_integrador
    integrador = obter_integrador('RJ', '100102')
    integrador.validar(guia)
"""
from .base_integrador import BaseIntegradorGNRE
from .integrador_gnre_nacional import IntegradorGnreNacional
from .integrador_pclanc import IntegradorPclanc

__all__ = [
    'BaseIntegradorGNRE',
    'IntegradorGnreNacional',
    'IntegradorPclanc',
    'obter_integrador',
]


def obter_integrador(uf, receita, ambiente=None):
    """
    Retorna o integrador apropriado para a (uf, receita).

    Utiliza o perfil JSON para decidir: se o perfil declara
    ``integracao == 'pclanc'`` (SP/ES), retorna ``IntegradorPclanc``;
    caso contrário retorna ``IntegradorGnreNacional``.
    """
    from app.services.gnre_uf_config import carregar_perfil

    uf = (uf or '').strip().upper()
    perfil = carregar_perfil(receita, uf)

    integracao = (perfil or {}).get('meta', {}).get('integracao', 'gnre_nacional')
    if integracao == 'pclanc':
        return IntegradorPclanc(ambiente=ambiente)

    return IntegradorGnreNacional(ambiente=ambiente)