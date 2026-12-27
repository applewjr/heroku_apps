"""base.html's error reporter, in Chrome: a page's own script error is sent to
POST /js-error; an error from code that isn't the page's (here
page.evaluate, standing in for an extension or the devtools console) is not;
and one page load sends at most three.

The planted errors are inline scripts written into the page's HTML as it's
served, which is how every page script arrives. (A script added later with
appendChild has no address in Chrome, so it wouldn't count as the page's; no
page adds its own scripts that way.)
"""

import json


def with_scripts(v, path, *scripts):
    """Opens `path` with `scripts` added to the end of its HTML."""
    def add(route):
        response = route.fetch()
        tags = ''.join('<script>%s</script>' % code for code in scripts)
        body = response.text().replace('</body>', tags + '</body>')
        headers = {k: val for k, val in response.headers.items() if k.lower() != 'content-length'}
        route.fulfill(status=response.status, headers=headers, body=body)

    v.page.route('**' + path, add)
    v.open(path)


def reports(v):
    """The /js-error requests the page sends from now on."""
    sent = []
    v.page.on('request', lambda r: sent.append(r) if r.url.endswith('/js-error') else None)
    return sent


def test_a_page_script_error_is_reported(visit):
    v = visit()
    sent = reports(v)
    with_scripts(v, '/about', 'setTimeout(function () { null.x; });')
    v.settle()
    [request] = sent
    body = json.loads(request.post_data)
    assert body['kind'] == 'error' and body['path'] == '/about'
    assert 'null' in body['message'] and body['line'] > 0 and body['col'] > 0
    assert request.response().status == 204


def test_an_unhandled_rejection_is_reported(visit):
    v = visit()
    sent = reports(v)
    with_scripts(v, '/about', 'Promise.reject(new Error("planted rejection"));')
    v.settle()
    [request] = sent
    body = json.loads(request.post_data)
    assert body['kind'] == 'rejection' and body['message'] == 'Error: planted rejection'
    assert body['line'] > 0


def test_an_error_from_code_that_is_not_the_pages_is_not_reported(visit):
    v = visit()
    sent = reports(v)
    v.open('/about')
    # The last names the page's address in its message only, which Chrome
    # puts at the top of the stack: still not a frame of the page's.
    v.page.evaluate("""() => {
        setTimeout(() => { throw new Error('not the page'); });
        Promise.reject(new Error('not the page either'));
        Promise.reject(new Error('not the page, though it says ' + location.href + ':5:6'));
    }""")
    v.settle()
    assert any('not the page' in problem for problem in v.problems)    # it did happen
    assert sent == []


def test_code_run_through_an_added_attribute_is_not_reported(visit):
    # How a program in a visitor's browser runs code inside the page: it adds
    # an on...= attribute and fires it. Chrome gives that the page's address,
    # and once the page has loaded counts its lines from the attribute, so it's
    # line 1. These don't use up the three either.
    v = visit()
    sent = reports(v)
    added = ('addEventListener("load", function () {'
             ' var d = document.createElement("div"); document.body.appendChild(d);'
             ' d.setAttribute("onclick", "self[\'1jd430r5fep%d\']()"); d.click(); });')
    real = 'addEventListener("load", function () { throw new Error("planted 0"); });'
    with_scripts(v, '/about', *[added % i for i in range(3)], real)
    v.settle()
    assert sum('1jd430r5fep' in problem for problem in v.problems) == 3    # they did happen
    assert [json.loads(r.post_data)['message'] for r in sent] == ['Uncaught Error: planted 0']


def test_minified_code_put_into_the_page_is_not_reported(visit):
    # A browser's own script (Brave's ad blocker on iPhone, seen 2026-12-27)
    # runs with the page's address, thousands of characters along one line.
    # These don't use up the three either.
    v = visit()
    sent = reports(v)
    far = ' ' * 6300
    with_scripts(v, '/about',
                 *[far + 'Promise.reject(new TypeError("standardSelectors %d"));' % i for i in range(2)],
                 *[far + 'throw new Error("standardSelectors %d");' % i for i in (2, 3)],
                 '\nthrow new Error("planted 0");')      # on a line of its own
    v.settle()
    assert sum('standardSelectors' in problem for problem in v.problems) == 4    # they did happen
    assert [json.loads(r.post_data)['message'] for r in sent] == ['Uncaught Error: planted 0']


def test_one_page_load_reports_three_errors_at_most(visit):
    v = visit()
    sent = reports(v)
    with_scripts(v, '/about', *['throw new Error("planted %d");' % i for i in range(4)])
    v.settle()
    assert [json.loads(r.post_data)['message'].split('planted ')[1] for r in sent] == ['0', '1', '2']


def test_noise_and_repeats_do_not_use_up_the_three(visit):
    # Known noise (JS_ERROR_IGNORE) and a message already sent are skipped
    # before they count, so the real errors after them still go.
    v = visit()
    sent = reports(v)
    # Whitespace counts as the server counts it: one space.
    with_scripts(v, '/about', 'throw new Error("planted 0");', 'throw new Error("planted\\n 0");',
                 'throw new Error("__gCrWeb is not defined");', 'throw new TypeError("Load\\n\\tfailed");',
                 *['throw new Error("planted %d");' % i for i in (1, 2, 3)])
    v.settle()
    assert [json.loads(r.post_data)['message'].split('planted ')[1] for r in sent] == ['0', '1', '2']


def test_a_rejection_the_browser_made_with_no_frames_is_reported(visit):
    # What `await res.json()` on an HTML page gives in Firefox (seen
    # 2026-12-15), and reportedly Safari: a SyntaxError with an empty stack.
    # Chrome fires no unhandledrejection for that one at all, so it's planted
    # here. A rejection that isn't an Error has no frames either, and could
    # be anyone's: not reported.
    v = visit()
    sent = reports(v)
    with_scripts(v, '/about', 'var e = new SyntaxError("planted frameless"); e.stack = ""; Promise.reject(e);',
                 'Promise.reject("a plain string");')
    v.settle()
    [request] = sent
    body = json.loads(request.post_data)
    assert body == {'kind': 'rejection', 'path': '/about', 'message': 'SyntaxError: planted frameless',
                    'line': 0, 'col': 0}
