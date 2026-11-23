/**
 * Monitoramento de progresso da integração (polling).
 * Usado no painel /integracao para exibir barra de progresso em tempo real.
 */
var timerProgresso = null;

function carregarStatus() {
    $.getJSON('/integracao/status', function (data) {
        $('#notas-pendentes').text(data.notas_pendentes);
        $('#guias-emitidas').text(data.guias_emitidas);
        $('#guias-erro').text(data.guias_erro || 0);
    });
}

function iniciarMonitoramentoProgresso() {
    var $card = $('#card-progresso');
    if ($card.length === 0) {
        return; // elemento de progresso não presente nesta página
    }
    $card.show();
    $('#titulo-processando').show();
    $('#resultado-automatico').hide();
    $('#resultado-manual').hide();
    if (timerProgresso) clearInterval(timerProgresso);
    timerProgresso = setInterval(monitorarProgresso, 2000);
    monitorarProgresso();
}

function pararMonitoramentoProgresso() {
    if (timerProgresso) {
        clearInterval(timerProgresso);
        timerProgresso = null;
    }
}

function monitorarProgresso() {
    $.getJSON('/integracao/progresso', function (data) {
        var $barra = $('#barra-progresso');
        if (!$barra.length) return;

        if (!data.executando) {
            // Processamento terminou
            pararMonitoramentoProgresso();
            // Oculta o spinner e o texto "Processamento em andamento"
            $('#titulo-processando').hide();
            $barra.css('width', '100%');
            if (data.etapa === 'erro') {
                $barra.removeClass('bg-success').addClass('bg-danger');
                $('#txt-percentual').text('Erro');
                $('#txt-etapa').text('❌ ' + (data.erro || 'Erro no processamento'));
            } else {
                $barra.removeClass('bg-danger').addClass('bg-success');
                $('#txt-percentual').text('100%');
                $('#txt-etapa').text('✅ Processamento concluído');
            }
            $('#txt-tempo').text('Tempo total: ' + (data.tempo_total || '--'));
            $('#txt-item').text('');
            carregarStatus();
            return;
        }

        // Ainda executando
        $barra.removeClass('bg-danger').addClass('bg-success');
        if (data.percentual !== null && data.percentual !== undefined) {
            $barra.css('width', data.percentual + '%');
            $('#txt-percentual').text(data.percentual + '%');
        } else {
            $barra.css('width', '25%');
            $('#txt-percentual').text('...');
        }

        var etapaTxt = data.etapa_descricao || data.etapa || 'Processando...';
        if (data.etapa === 'emitindo' && data.item_atual && data.total_itens) {
            etapaTxt += ' (' + data.item_atual + ' de ' + data.total_itens + ')';
        }
        $('#txt-etapa').text('⏳ ' + etapaTxt);
        $('#txt-tempo').text('Tempo decorrido: ' + (data.tempo_decorrido || '0s'));
        $('#txt-item').text(data.item_descricao || '');
    }).fail(function () {
        // Se a chamada falhar, tenta novamente no próximo tick
    });
}

// Inicia monitoramento automaticamente quando o usuário clicar
// em "Executar" (manual ou automático) no painel /integracao.
$(document).ready(function () {
    $('#btn-automatico, #btn-manual').on('click', function () {
        // pequeno atraso para o POST disparar antes do primeiro poll
        setTimeout(iniciarMonitoramentoProgresso, 100);
    });
});