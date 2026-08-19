/* AI Metadata Audit UI: status polling, start/cancel, retry, reset, schedule. */
(function () {
  'use strict';

  var POLL_INTERVAL_MS = 4000;
  var state = {
    running: false,
    activeRun: null,
    pollTimer: null,
    strings: {}
  };

  function showNotification(message, type) {
    type = type || 'info';
    var alertDiv = $('<div>')
      .addClass('alert alert-' + type + ' alert-dismissible fade in')
      .attr('role', 'alert')
      .css({
        'position': 'fixed', 'top': '70px', 'right': '20px', 'z-index': '9999',
        'min-width': '300px', 'max-width': '500px', 'box-shadow': '0 4px 8px rgba(0,0,0,0.2)'
      })
      .html('<button type="button" class="close" data-dismiss="alert" aria-label="Close"><span aria-hidden="true">&times;</span></button>' + message);
    $('body').append(alertDiv);
    setTimeout(function () { alertDiv.alert('close'); }, 5000);
  }

  function apiPost(url, body) {
    var csrfToken = $("input[name='csrf_token']").val() || '';
    return fetch(getPath() + url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded',
        'X-CSRFToken': csrfToken
      },
      body: body || ''
    }).then(function (r) {
      if (!r.ok) {
        return r.json().then(function (err) { throw new Error((err && err.error) || 'HTTP ' + r.status); });
      }
      return r.json();
    });
  }

  function apiGet(url) {
    return fetch(getPath() + url, { credentials: 'same-origin' }).then(function (r) { return r.json(); });
  }

  function phaseLabel(run) {
    if (!run) { return ''; }
    if (run.cancel_requested) { return state.strings.cancelling; }
    if (run.auto_applied > 0) { return state.strings.applying; }
    if (run.books_processed > 0) { return state.strings.auditing; }
    return state.strings.backup;
  }

  function renderStatus(run) {
    var $box = $('#run-status');
    if (!run) {
      state.running = false;
      $box.hide();
      return;
    }
    state.running = true;
    if ($box.find('#phase-indicator').length === 0) {
      $box.html(
        '<h4 style="color: #f8be03;">' + state.strings.started + ' #' + run.id + '</h4>' +
        '<div id="phase-indicator" style="margin-bottom: 8px;"><span id="phase-label" class="label label-primary"></span></div>' +
        '<div class="progress" style="height: 22px;"><div id="audit-progress" class="progress-bar progress-bar-success" role="progressbar" style="width: 0%"></div></div>' +
        '<p id="run-counters" style="font-size: small; color: whitesmoke;"></p>' +
        '<p id="current-book" style="font-size: small; color: whitesmoke;"></p>' +
        '<button id="cancel-btn" class="btn btn-default" style="width: 120px;">' + (state.strings.cancel || 'Cancel') + '</button>'
      );
      $('#cancel-btn').on('click', function () { doCancel(); });
    }
    $('#phase-label').text(phaseLabel(run));
    var total = run.batch_size || 0;
    var pct = 0;
    if (run.books_processed && (total === 0 || run.books_processed <= total)) {
      // Unknown total until candidates are counted; show monotonic progress.
      pct = total > 0 ? Math.min(100, Math.round(100 * run.books_processed / total)) : Math.min(97, run.books_processed % 100);
    }
    $('#audit-progress').css('width', pct + '%').text(run.books_processed ? pct + '%' : '');
    $('#run-counters').text(
      state.strings.processed + ': ' + run.books_processed +
      ' · ' + state.strings.ok + ': ' + run.books_ok +
      ' · ' + state.strings.issues + ': ' + run.issues_found +
      ' · ' + state.strings.applied + ': ' + run.auto_applied +
      ' · ' + state.strings.queued + ': ' + run.queued_review +
      ' · ' + state.strings.errors + ': ' + run.errors +
      ' · ' + state.strings.aiCalls + ': ' + run.ai_calls
    );
    $box.show();
  }

  function poll() {
    apiGet('/cwa-ai-metadata-audit/status').then(function (data) {
      renderStatus(data.run || null);
      if (data.run) {
        state.pollTimer = setTimeout(poll, POLL_INTERVAL_MS);
      }
    }).catch(function (e) {
      console.error('Status poll failed', e);
      state.pollTimer = setTimeout(poll, POLL_INTERVAL_MS * 2);
    });
  }

  function doStart() {
    var scope = $('#scope-select').val();
    if (scope === 'ids') {
      var ids = ($('#ids-input').val() || '').split(',').map(function (s) { return s.trim(); }).filter(Boolean);
      if (!ids.length) {
        $('#start-error').text(state.strings.startError + ': ' + 'no book IDs');
        $('#start-error').show();
        return;
      }
      scope = 'ids:' + ids.join(',');
    }
    var mode = $('#mode-select').val();
    var batch = $('#batch-input').val() || '';
    var confirmText = null;
    if (mode === 'full') { confirmText = state.strings.confirmFull; }
    else if (mode === 'fill_missing') { confirmText = state.strings.confirmFill; }
    if (confirmText && !window.confirm(confirmText)) { return; }

    $('#start-error').hide();
    var body = 'scope=' + encodeURIComponent(scope) + '&mode=' + encodeURIComponent(mode) + '&batch_size=' + encodeURIComponent(batch);
    apiPost('/cwa-ai-metadata-audit/start', body).then(function () {
      state.running = true;
      $('#start-btn').prop('disabled', true);
      poll();
    }).catch(function (e) {
      $('#start-error').text(state.strings.startError + ': ' + e.message);
      $('#start-error').show();
    });
  }

  function doCancel() {
    $('#cancel-btn').prop('disabled', true).text(state.strings.cancelling);
    apiPost('/cwa-ai-metadata-audit/cancel').catch(function (e) {
      console.error(e);
      $('#cancel-btn').prop('disabled', false);
    });
  }

  function scheduleAudit(delayMinutes) {
    apiGet('/cwa-ai-metadata-audit/schedule/' + delayMinutes).then(function () {
      showNotification(state.strings.scheduled, 'success');
    }).catch(function (e) {
      showNotification(state.strings.scheduleError + ': ' + e.message, 'danger');
    });
  }

  function init(opts) {
    state.running = !!opts.running;
    state.activeRun = opts.activeRun || null;
    state.strings = opts.strings || state.strings;
    if (typeof window.getPath !== 'function') {
      window.getPath = function (path) { return path; };
    }
    $('#start-form').on('submit', function (e) { e.preventDefault(); doStart(); });
    $('#scope-select').on('change', function () {
      $('#ids-input-group').toggle($('#scope-select').val() === 'ids');
    });
    $('#reset-stale-btn').on('click', function () {
      apiPost('/cwa-ai-metadata-audit/reset-stale').then(function () {
        showNotification(state.strings.resetStale, 'success');
        window.location.reload();
      }).catch(function (e) {
        showNotification(state.strings.resetStale + ': ' + e.message, 'danger');
      });
    });
    $('.retry-btn').on('click', function () {
      var runId = $(this).data('run-id');
      apiPost('/cwa-ai-metadata-audit/retry/' + runId).then(function () {
        window.location.reload();
      }).catch(function (e) {
        showNotification(state.strings.startError + ': ' + e.message, 'danger');
      });
    });
    if (state.running) {
      $('#start-btn').prop('disabled', true);
      renderStatus(state.activeRun);
      poll();
    }
  }

  window.auditUi = { init: init, scheduleAudit: scheduleAudit, poll: poll };
})();
