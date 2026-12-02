import json

from fastapi.testclient import TestClient

from rolewatch import api


def test_request_validation_logs_safe_reason_and_propagates_id(capsys):
    client = TestClient(api.app)
    response = client.post('/api/profile/work-suggestions', json={'prompt': 'private' * 1000},
                           headers={'x-request-id': 'f7e62e72-3141-4f17-9fb8-fc2581331244'})
    assert response.status_code == 422
    assert response.headers['x-request-id'] == 'f7e62e72-3141-4f17-9fb8-fc2581331244'
    logs = capsys.readouterr().out
    assert 'private' not in logs
    events = [json.loads(line) for line in logs.splitlines() if line.startswith('{')]
    event = next(event for event in events if event['message'] == 'request_completed')
    assert event['reason'] == 'validation_error'
    assert event['status'] == 422
    assert event['route'] == '/api/profile/work-suggestions'


def test_application_events_and_logger_records_share_one_safe_output(capsys):
    import logging
    from rolewatch.telemetry import context, event

    with context(request_id='f7e62e72-3141-4f17-9fb8-fc2581331244'):
        event('request_completed', status=200, private='sensitive content')
        logging.getLogger('rolewatch.events').warning('resume_suggestions_rejected', extra={
            'source_not_found_count': 2, 'skill_length_count': 1, 'private': 'sensitive content',
        })
    request, resume = map(json.loads, capsys.readouterr().out.splitlines())
    assert request['message'] == 'request_completed'
    assert request['status'] == 200
    assert resume['message'] == 'resume_suggestions_rejected'
    assert resume['source_not_found_count'] == 2
    assert resume['skill_length_count'] == 1
    for record in (request, resume):
        assert record['request_id'] == 'f7e62e72-3141-4f17-9fb8-fc2581331244'
        assert 'private' not in record


def test_resume_rejection_reports_reason_without_content(monkeypatch, capsys):
    from contextlib import nullcontext

    monkeypatch.setattr(api, 'db', nullcontext)
    monkeypatch.setattr(api, 'profile_data', lambda _: {})
    def reject(*_):
        raise ValueError('A suggested experience statement is not supported by the résumé.')
    monkeypatch.setattr(api.resume, 'preview', reject)
    response = TestClient(api.app).post('/api/profile/resume/preview', json={'text': 'private content'})
    assert response.status_code == 422
    logs = capsys.readouterr().out
    assert 'private content' not in logs
    event = next(json.loads(line) for line in logs.splitlines() if 'request_completed' in line)
    assert event['reason'] == 'resume_experience_unsupported'


def test_invalid_request_id_is_replaced_and_never_logged(capsys):
    response = TestClient(api.app).post('/api/profile/work-suggestions', json={'prompt': 'x' * 3000},
                                        headers={'x-request-id': 'private-token'})
    from uuid import UUID
    UUID(response.headers['x-request-id'])
    assert 'private-token' not in capsys.readouterr().out


def test_unhandled_dependency_failure_is_safe_and_correlated(monkeypatch, capsys):
    from contextlib import contextmanager

    @contextmanager
    def broken_db():
        raise RuntimeError('private dependency details')
        yield
    monkeypatch.setattr(api, 'db', broken_db)
    response = TestClient(api.app).get('/api/health')
    assert response.status_code == 500
    logs = capsys.readouterr().out
    assert 'private dependency details' not in logs
    event = next(json.loads(line) for line in logs.splitlines() if 'request_completed' in line)
    assert event['reason'] == 'unhandled_error'
    assert event['request_id'] == response.headers['x-request-id']


def test_manual_spans_preserve_upstream_trace_without_exception_content(monkeypatch):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from rolewatch import telemetry

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, 'tracer', provider.get_tracer('test'))
    response = TestClient(api.app).post('/api/profile/work-suggestions', json={'prompt': 'x' * 3000},
        headers={'traceparent': '00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01'})
    assert response.status_code == 422
    span = next(span for span in exporter.get_finished_spans() if span.name == 'http.request')
    assert format(span.context.trace_id, '032x') == '4bf92f3577b34da6a3ce929d0e0e4736'
    assert format(span.parent.span_id, '016x') == '00f067aa0ba902b7'
    assert 'prompt' not in str(span.attributes)
    provider.shutdown()


def test_failed_stage_span_has_no_exception_text(monkeypatch, capsys):
    import pytest
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from rolewatch import telemetry

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, 'tracer', provider.get_tracer('test'))
    with pytest.raises(TimeoutError), telemetry.context(run_id='test-run'), telemetry.stage('model_call'):
        raise TimeoutError('private provider detail')
    span = exporter.get_finished_spans()[0]
    assert span.attributes['error.reason'] == 'timeout'
    assert span.attributes['rolewatch.run_id'] == 'test-run'
    assert not span.events
    assert 'private provider detail' not in capsys.readouterr().out
    provider.shutdown()


def test_provider_wrapper_preserves_safe_failure_category():
    from rolewatch.telemetry import failure_reason

    try:
        try:
            raise TimeoutError('private provider detail')
        except TimeoutError as exc:
            raise RuntimeError('private wrapper detail') from exc
    except RuntimeError as exc:
        assert failure_reason(exc) == 'timeout'


def test_urlopen_timeout_preserves_safe_failure_category(capsys):
    from urllib.error import URLError

    import pytest
    from rolewatch.telemetry import stage

    with pytest.raises(URLError), stage('exa_request', provider='exa'):
        raise URLError(TimeoutError('private provider detail'))
    output = capsys.readouterr().out
    assert json.loads(output)['reason'] == 'timeout'
    assert 'private provider detail' not in output
