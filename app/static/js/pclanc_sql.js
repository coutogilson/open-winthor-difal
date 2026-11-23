// Modal SQL PCLANC - aba Guias
(function () {
    'use strict';
    var sqlCompletoAtual = '';
    var guiaIdAtual = null;
    var URL_BASE = '/guias/';

    function exibirMensagem(texto) {
        var body = document.getElementById('pclancSqlBody');
        body.innerHTML = '';
        body.textContent = texto;
    }

    function copiarFallback(t) {
        var ta = document.createElement('textarea');
        ta.value = t;
        ta.style.position = 'fixed';
        ta.style.left = '-9999px';
        document.body.appendChild(ta);
        ta.select();
        try {
            document.execCommand('copy');
            window.alert('Script SQL copiado! Cole no DBeaver.');
        } catch (e) {
            window.alert('Nao foi possivel copiar automaticamente.');
        }
        document.body.removeChild(ta);
    }

    function copiarTexto(t) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(t).then(function () {
                window.alert('Script SQL copiado! Cole no DBeaver.');
            }, function () {
                copiarFallback(t);
            });
        } else {
            copiarFallback(t);
        }
    }

    function exibirResultadoLancamento(tipo, texto) {
        var el = document.getElementById('pclancLancarResult');
        if (!el) return;
        el.className = 'alert ' + tipo;
        el.textContent = texto;
    }

    function ocultarResultadoLancamento() {
        var el = document.getElementById('pclancLancarResult');
        if (!el) return;
        el.className = 'alert d-none';
        el.textContent = '';
    }

    function setBtnLancarHabilitado(habilitado) {
        var btn = document.getElementById('btn-lancar-pclanc');
        if (btn) btn.disabled = !habilitado;
    }

    function setStatusLancamento(texto) {
        var status = document.getElementById('pclanc-lancar-status');
        if (status) status.textContent = texto || '';
    }

    window.abrirModalPclancSQL = function (guiaId) {
        guiaIdAtual = guiaId;
        $('#pclancSqlModal').modal('show');
        exibirMensagem('Carregando script SQL...');
        $('#pclanc-sql-info').text('Carregando dados da guia...');
        ocultarResultadoLancamento();
        setStatusLancamento('');
        setBtnLancarHabilitado(true);

        $.getJSON(URL_BASE + guiaId + '/pclanc-sql')
            .done(function (data) {
                if (data.erro) {
                    exibirMensagem(data.erro);
                    return;
                }
                sqlCompletoAtual = data.sql_completo || '';
                var info = 'Guia #' + data.guia_id;
                if (data.numnota) { info += ' | Nota ' + data.numnota; }
                if (data.uf) { info += ' | UF ' + data.uf; }
                if (data.valor_total) { info += ' | R$ ' + data.valor_total.toFixed(2); }
                $('#pclanc-sql-info').text(info);

                var body = document.getElementById('pclancSqlBody');
                var pre = document.createElement('pre');
                pre.className = 'bg-dark text-light p-3 rounded mb-0';
                pre.style.cssText = 'font-size:0.72em;white-space:pre-wrap;max-height:60vh;overflow-y:auto;';
                pre.textContent = sqlCompletoAtual;
                body.innerHTML = '';
                body.appendChild(pre);
            })
            .fail(function (xhr) {
                var d = xhr.responseJSON || { erro: 'Erro desconhecido.' };
                exibirMensagem(d.erro || 'Erro ao carregar o SQL.');
            });
    };

    window.copiarSqlPclanc = function () {
        if (!sqlCompletoAtual) {
            window.alert('Nenhum SQL carregado para copiar.');
            return;
        }
        copiarTexto(sqlCompletoAtual);
    };

    // ============ Lançar no PCLANC via sistema (escrita autorizada pelo usuário) ============
    window.lancarPclancViaSistema = function () {
        if (!guiaIdAtual) {
            exibirResultadoLancamento('alert-warning', 'Nenhuma guia carregada no modal.');
            return;
        }

        // Confirmação explícita do usuário (escreve no Oracle PCLANC)
        var confirmado = window.confirm(
            'CONFIRMAÇÃO DE ESCRITA NO ORACLE\n\n' +
            'Esta ação executa INSERT no PCLANC (via sistema):\n' +
            '- Consulta e reserva o próximo RECNUM (PCCONSUM)\n' +
            '- Insere o lançamento de DIFAL no PCLANC\n' +
            '- Grava o lançamento no controle local (SQLite)\n\n' +
            'Confirma o lançamento da guia #' + guiaIdAtual + ' no Winthor?'
        );
        if (!confirmado) return;

        setBtnLancarHabilitado(false);
        setStatusLancamento('Executando escrita no PCLANC (Oracle)...');
        ocultarResultadoLancamento();

        $.ajax({
            url: URL_BASE + guiaIdAtual + '/pclanc-lancar',
            type: 'POST',
            dataType: 'json'
        }).done(function (data) {
            setBtnLancarHabilitado(true);
            setStatusLancamento('');
            if (data.sucesso) {
                exibirResultadoLancamento('alert-success', data.mensagem || 'Lançamento realizado com sucesso.');
            } else {
                exibirResultadoLancamento('alert-danger', data.erro || 'Falha ao lançar no PCLANC.');
            }
        }).fail(function (xhr) {
            setBtnLancarHabilitado(true);
            setStatusLancamento('');
            var d = xhr.responseJSON || { erro: 'Erro desconhecido ao lançar no PCLANC.' };
            exibirResultadoLancamento('alert-danger', d.erro || 'Erro desconhecido ao lançar no PCLANC.');
        });
    };

    document.addEventListener('click', function (ev) {
        var el = ev.target;
        while (el && el !== document) {
            if (el.classList && el.classList.contains('btn-pclanc-sql')) {
                var id = el.getAttribute('data-guia-id');
                if (id) { abrirModalPclancSQL(id); }
                return;
            }
            el = el.parentNode;
        }
    });
})();