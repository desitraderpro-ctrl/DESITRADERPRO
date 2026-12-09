"""One upstream graph per immutable request, with JSON progress on stdout."""
import json
import sys
import threading


def main():
    request = json.loads(sys.stdin.buffer.readline(131073))
    from .tradingagents_runner import run_review
    output_lock = threading.Lock()

    def progress(agent):
        with output_lock:
            print(json.dumps({'type': 'agent', 'agent': agent}, allow_nan=False, default=str), flush=True)

    try:
        result = run_review(request['context'], request['config'], on_agent=progress)
    except Exception as error:
        # SDK errors can contain headers, prompt fragments, or credentials.
        # Persist a stable code and exception class, never its raw message.
        result = {'status': 'ERROR', 'reason': 'UPSTREAM_REVIEW_FAILED',
                  'error_code': 'UPSTREAM_REVIEW_FAILED', 'error_type': type(error).__name__}
    print(json.dumps({'type': 'result', 'result': result}, allow_nan=False, default=str), flush=True)


if __name__ == '__main__':
    main()
