"""Integradores de GNRE por UF (contrato ABC).

Preparação para futura expansão SP/ES (que possuem sistemas próprios):
- ``IntegradorGnreNacional`` → fluxo atual (SOAP portal GNRE Nacional).
- ``IntegradorPclanc`` → stub p/ UFs que lançam direto no Oracle PCLANC (SP/ES).
- ``obter_integrador(uf, receita)`` → factory que escolhe pelo perfil JSON.

O contrato ABC permite plugar novos integradores (ex.: integração própria
da EFD/SEFAZ de SP/ES) sem alterar rotas/templates/gnre_service (UX intacto).
"""
import abc


class BaseIntegradorGNRE(abc.ABC):
    """Contrato mínimo de um integrador GNRE para uma UF/receita."""

    @abc.abstractmethod
    def config_receita(self, uf, receita, ambiente=None):
        """Retorna o perfil/configuração da (uf, receita) no ambiente."""

    @abc.abstractmethod
    def gerar_xml(self, guia):
        """Gera o XML/lote de emissão da guia (bytes)."""

    @abc.abstractmethod
    def enviar(self, guia, autorizar_envio=False):
        """Envia a guia ao canal de emissão (retorna dict de resultado)."""

    @abc.abstractmethod
    def consultar(self, guia):
        """Consulta a situação/resultado da guia junto à UF/portal."""

    def validar(self, guia, ambiente=None):
        """
        Valida a guia antes do envio (usa o validador por perfil quando aplicável).
        Retorna lista de erros (vazia = pronto).
        """
        from app.services.validador_uf import validar_guia_para_envio
        return validar_guia_para_envio(guia, ambiente=ambiente or 'producao')