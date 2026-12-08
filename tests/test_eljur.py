import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, call, patch

from playwright.sync_api import Browser, Error, sync_playwright

from mcp_eljur import eljur


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        playwright = patch.object(eljur, "sync_playwright").start()
        self.browser = Mock(spec=Browser)
        playwright.return_value.__enter__.return_value.chromium.launch.return_value = self.browser
        self.setup_page = patch.object(eljur, "_setup_page").start()
        patch.object(eljur, "_ensure_logged_in", side_effect=eljur.InvalidCredentialsError).start()

    def run_until_login_error(self, operation):
        with self.assertRaises(eljur.InvalidCredentialsError):
            operation()
        self.browser.new_context.return_value.close.assert_called_once_with()
        self.browser.close.assert_called_once_with()

    def test_missing_and_invalid_cache_start_clean_in_both_tools(self):
        tools = (lambda: eljur.get_homework(True), eljur.get_marks)
        for operation in tools:
            for content in (
                None,
                b"\xff",
                b"{",
                b"null",
                b"[]",
                b"{}",
                b'{"cookies": [], "origins": {}}',
                b'{"cookies": [null], "origins": []}',
                b'{"cookies": [], "origins": [{"origin": "http://example.test", "localStorage": [null]}]}',
            ):
                with self.subTest(operation=operation, content=content):
                    self.browser.reset_mock()
                    with tempfile.TemporaryDirectory() as directory:
                        cache = Path(directory) / "session.json"
                        if content is not None:
                            cache.write_bytes(content)
                        with patch.object(eljur, "SESSION_PATH", cache):
                            self.run_until_login_error(operation)
                    self.browser.new_context.assert_called_once()
                    self.assertIsNone(self.browser.new_context.call_args.kwargs.get("storage_state"))

    def test_unreadable_cache_starts_clean(self):
        cache = Mock(spec=Path)
        cache.read_text.side_effect = PermissionError
        with patch.object(eljur, "SESSION_PATH", cache):
            self.run_until_login_error(eljur.get_marks)
        cache.read_text.assert_called_once_with(encoding="utf-8")
        self.assertIsNone(self.browser.new_context.call_args.kwargs.get("storage_state"))

    def test_valid_cache_is_read_once_and_passed_as_data(self):
        state = {"cookies": [], "origins": []}
        cache = Mock(spec=Path)
        cache.read_text.return_value = json.dumps(state)
        with patch.object(eljur, "SESSION_PATH", cache):
            self.run_until_login_error(eljur.get_marks)
        cache.read_text.assert_called_once_with(encoding="utf-8")
        self.browser.new_context.assert_called_once_with(storage_state=state)

    def test_playwright_state_error_retries_once_with_clean_context(self):
        state = {"cookies": [], "origins": []}
        cache = Mock(spec=Path)
        cache.read_text.return_value = json.dumps(state)
        self.browser.new_context.side_effect = [
            Error("Browser.new_context: Error setting storage state:\nInvalid origin"),
            self.browser.new_context.return_value,
        ]
        with patch.object(eljur, "SESSION_PATH", cache):
            self.run_until_login_error(eljur.get_marks)
        self.assertEqual(self.browser.new_context.call_args_list, [call(storage_state=state), call()])
        cache.read_text.assert_called_once_with(encoding="utf-8")

    def test_unrelated_context_error_propagates_and_browser_closes(self):
        state = {"cookies": [], "origins": []}
        cache = Mock(spec=Path)
        cache.read_text.return_value = json.dumps(state)
        error = Error("Browser.new_context: Browser has been closed")
        self.browser.new_context.side_effect = error
        with patch.object(eljur, "SESSION_PATH", cache), self.assertRaises(Error) as raised:
            eljur.get_homework(True)
        self.assertIs(raised.exception, error)
        self.browser.new_context.assert_called_once_with(storage_state=state)
        self.browser.close.assert_called_once_with()
        self.setup_page.assert_not_called()


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.playwright = playwright
        cls.browser = playwright.chromium.launch(timeout=6000)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        self.page = context.new_page()
        self.page.set_default_timeout(1200)

    def test_subject_comments_follow_delayed_renders_with_empty_and_identical_text(self):
        self.page.set_content("""
            <div id="g0_fio">
                <button class="cell" name="algebra">Algebra</button>
                <button class="cell" name="geometry">Geometry</button>
                <button class="cell" name="physics">Physics</button>
                <button class="cell" name="history">History</button>
            </div>
            <div id="g0_marks"><div class="cells_marks">
                <div class="cell" name="algebra"><div class="cell-data"> 5 </div></div>
                <div class="cell" name="algebra"><div class="cell-data"> Н </div></div>
                <div class="cell" name="algebra"><div class="cell-data"> </div></div>
            </div></div>
            <div id="g0_comments"><p>Previous subject</p></div>
            <script>
                const panel = document.querySelector('#g0_comments');
                const output = {
                    algebra: '<p>Same comment</p>',
                    geometry: '<p>Same comment</p>',
                    physics: '',
                    history: '<p>History comment</p>',
                };
                document.querySelector('#g0_fio').addEventListener('click', event => {
                    if (event.target.name === 'algebra') panel.replaceChildren();
                    if (event.target.name === 'physics') panel.setAttribute('aria-busy', 'true');
                    setTimeout(() => {
                        if (event.target.name === 'geometry') {
                            panel.querySelector('p').textContent = 'Same comment';
                        } else {
                            panel.innerHTML = output[event.target.name];
                        }
                        panel.removeAttribute('aria-busy');
                        panel.dataset.rendered = event.target.name;
                    }, 110);
                });
            </script>
        """)
        expected = [
            ("algebra", ["5"], ["Same comment"]),
            ("geometry", [], ["Same comment"]),
            ("physics", [], []),
            ("history", [], ["History comment"]),
        ]
        for name, marks, comments in expected:
            with self.subTest(name=name):
                subject = self.page.locator(f'#g0_fio > button[name="{name}"]')
                descriptions = eljur._get_subject_comments(self.page, subject)
                self.assertEqual(
                    eljur._get_subject_marks(self.page, subject, descriptions),
                    eljur.SubjectMarks(name, marks, comments),
                )
                self.assertEqual(self.page.locator("#g0_comments").get_attribute("data-rendered"), name)

    def test_unchanged_previous_comments_are_never_attributed_to_clicked_subject(self):
        self.page.set_content("""
            <div id="g0_fio"><button class="cell" name="physics">Physics</button></div>
            <div id="g0_comments"><p>Previous subject</p></div>
        """)
        with self.assertLogs("mcp_eljur.eljur", level="WARNING"):
            self.assertIsNone(eljur._get_subject_comments(self.page, self.page.locator("button")))

    def test_late_comments_cannot_be_attributed_after_unconfirmed_render(self):
        self.page.set_content("""
            <button>Успеваемость</button>
            <div id="g0_header">Marks</div>
            <div id="g0_fio">
                <button class="cell" name="algebra">Algebra</button>
                <button class="cell" name="geometry">Geometry</button>
            </div>
            <div id="g0_marks"><div class="cells_marks">
                <div class="cell" name="algebra"><div class="cell-data">5</div></div>
                <div class="cell" name="geometry"><div class="cell-data">4</div></div>
            </div></div>
            <div id="g0_comments"><p>Previous subject</p></div>
            <script>
                let respondToAlgebra;
                document.querySelector('[name="algebra"]').onclick = () => {
                    const placeholder = document.createElement('div');
                    placeholder.id = 'g0_comments';
                    document.querySelector('#g0_comments').replaceWith(placeholder);
                    respondToAlgebra = () => {
                        document.querySelector('#g0_comments').innerHTML = '<p>Algebra comment</p>';
                    };
                };
                document.querySelector('[name="geometry"]').onclick = () => {
                    setTimeout(respondToAlgebra, 40);
                };
            </script>
        """)
        with (
            patch.object(eljur, "_eljur_page", return_value=nullcontext(self.page)),
            patch.object(eljur, "COMMENT_TIMEOUT_MS", 350),
            self.assertLogs("mcp_eljur.eljur", level="WARNING"),
        ):
            result = eljur.get_marks()
        self.assertEqual(result, [
            eljur.SubjectMarks("algebra", ["5"], []),
            eljur.SubjectMarks("geometry", ["4"], []),
        ])
        self.page.get_by_text("Algebra comment", exact=True).wait_for()

    def test_completed_empty_panel_replacement_can_return_no_comments(self):
        self.page.set_content("""
            <button name="physics">Physics</button>
            <div id="g0_comments"><p>Previous subject</p></div>
            <script>
                document.querySelector('button').onclick = () => {
                    const replacement = document.createElement('div');
                    replacement.id = 'g0_comments';
                    replacement.setAttribute('aria-busy', 'true');
                    document.querySelector('#g0_comments').replaceWith(replacement);
                    setTimeout(() => replacement.setAttribute('aria-busy', 'false'), 70);
                };
            </script>
        """)
        with patch.object(eljur, "COMMENT_TIMEOUT_MS", 350):
            self.assertEqual(eljur._get_subject_comments(self.page, self.page.locator("button")), [])

    def test_preselected_subject_can_keep_the_current_comments(self):
        self.page.set_content("""
            <button name="physics" aria-selected="true">Physics</button>
            <div id="g0_comments"><p>Physics comment</p></div>
            <script>
                document.querySelector('button').onclick = () => {
                    document.querySelector('#g0_comments').replaceChildren();
                    setTimeout(() => {
                        document.querySelector('#g0_comments').innerHTML = '<p>Late physics</p>';
                    }, 600);
                };
            </script>
        """)
        with patch.object(eljur, "COMMENT_TIMEOUT_MS", 350):
            self.assertEqual(
                eljur._get_subject_comments(self.page, self.page.locator("button")),
                ["Physics comment"],
            )

    def test_loaded_empty_marks_grid_returns_empty_list(self):
        def setup(context):
            page = context.new_page()
            page.set_default_timeout(900)
            page.set_content("""
                <a href="#">Учёба</a><button>Успеваемость</button>
                <script>
                    document.querySelector('button').onclick = () => setTimeout(() => {
                        document.body.insertAdjacentHTML('beforeend',
                            '<div id="g0_header">Marks</div><div id="g0_fio"></div><div id="g0_marks"></div>'
                        );
                    }, 100);
                </script>
            """)
            return page

        with tempfile.TemporaryDirectory() as directory:
            with patch.object(eljur, "SESSION_PATH", Path(directory) / "session.json"):
                with (
                    patch.object(eljur, "_setup_page", side_effect=setup),
                    patch.object(eljur, "sync_playwright", return_value=nullcontext(self.playwright)),
                ):
                    self.assertEqual(eljur.get_marks(), [])

    def test_marks_wait_for_staggered_rows_in_an_attached_grid(self):
        self.page.set_content("""
            <button>Успеваемость</button>
            <main aria-busy="true">
                <div id="g0_header">Marks</div>
                <div id="g0_fio"></div>
                <div id="g0_marks"></div>
                <div id="g0_comments"><p>Algebra comment</p></div>
            </main>
            <script>
                document.querySelector('button').onclick = () => {
                    setTimeout(() => {
                        document.querySelector('#g0_fio').innerHTML =
                            '<button class="cell" name="algebra" aria-selected="true">Algebra</button>';
                    }, 160);
                    setTimeout(() => {
                        document.querySelector('#g0_marks').innerHTML = `
                            <div class="cells_marks"><div class="cell" name="algebra">
                                <span class="cell-data">5</span>
                            </div></div>
                        `;
                        document.querySelector('main').setAttribute('aria-busy', 'false');
                    }, 300);
                };
            </script>
        """)
        with (
            patch.object(eljur, "_eljur_page", return_value=nullcontext(self.page)),
            patch.object(eljur, "FIRST_ROWS_TIMEOUT_MS", 120),
        ):
            self.assertEqual(eljur.get_marks(), [eljur.SubjectMarks("algebra", ["5"], ["Algebra comment"])])

    def test_loaded_homework_weeks_can_have_zero_one_or_seven_days(self):
        self.page.set_content('<a href="dnevnik/week.-1">следующая неделя</a><main></main>')
        for count in (1, 0, 7):
            with self.subTest(days=count):
                self.page.locator("main").evaluate(
                    """(main, count) => {
                        main.innerHTML = Array.from({length: count}, (_, index) =>
                            `<article class="dnevnik-day">
                                <b class="dnevnik-day__title">Day ${index}</b>
                                <div class="dnevnik-lesson">
                                    <span class="js-rt_licey-dnevnik-subject">Algebra</span>
                                    <span class="dnevnik-lesson__task">Exercise</span>
                                </div>
                            </article>`
                        ).join("");
                    }""",
                    count,
                )
                self.assertEqual(
                    eljur._get_current_week_homework(self.page),
                    [f"Day {idx}, Algebra: ['Exercise']" for idx in range(count)],
                )

    def test_homework_waits_for_week_navigation_when_current_week_is_empty(self):
        self.page.set_content("""
            <main></main>
            <script>
                const main = document.querySelector('main');
                setTimeout(() => {
                    main.innerHTML = '<a href="dnevnik/week.-1">Next</a>';
                    main.querySelector('a').onclick = event => {
                        event.preventDefault();
                        main.setAttribute('aria-busy', 'true');
                        main.innerHTML = '<span>следующая неделя</span>';
                        setTimeout(() => {
                            main.insertAdjacentHTML('beforeend', `
                                <article class="dnevnik-day">
                                    <b class="dnevnik-day__title">Day</b>
                                    <div class="dnevnik-lesson">
                                        <span class="js-rt_licey-dnevnik-subject">Algebra</span>
                                        <span class="dnevnik-lesson__task">Exercise</span>
                                    </div>
                                </article>
                            `);
                            main.setAttribute('aria-busy', 'false');
                        }, 220);
                    }
                }, 100);
            </script>
        """)
        with (
            patch.object(eljur, "_eljur_page", return_value=nullcontext(self.page)),
            patch.object(eljur, "FIRST_ROWS_TIMEOUT_MS", 120),
        ):
            self.assertEqual(eljur.get_homework(True), [])
            self.assertEqual(eljur.get_homework(False), ["Day, Algebra: ['Exercise']"])

    def test_homework_waits_for_delayed_new_week_when_old_link_text_matches(self):
        self.page.set_content("""
            <main>
                <a href="dnevnik/week.-1">следующая неделя</a>
                <article class="dnevnik-day">
                    <b class="dnevnik-day__title">Day</b>
                    <div class="dnevnik-lesson">
                        <span class="js-rt_licey-dnevnik-subject">Algebra</span>
                        <span class="dnevnik-lesson__task">Current assignment</span>
                    </div>
                </article>
            </main>
            <script>
                document.querySelector('a').onclick = event => {
                    event.preventDefault();
                    setTimeout(() => {
                        document.querySelector('.dnevnik-lesson__task').textContent = 'Next assignment';
                    }, 180);
                };
            </script>
        """)
        with patch.object(eljur, "_eljur_page", return_value=nullcontext(self.page)):
            self.assertEqual(eljur.get_homework(False), [
                "Day, Algebra: ['Current assignment']",
                "Day, Algebra: ['Next assignment']",
            ])

    def test_homework_waits_for_days_after_the_week_controls(self):
        self.page.set_content("""
            <main aria-busy="true">
                <a href="dnevnik/week.-1">следующая неделя</a>
            </main>
            <script>
                setTimeout(() => {
                    document.querySelector('main').insertAdjacentHTML('beforeend', `
                        <article class="dnevnik-day">
                            <b class="dnevnik-day__title">Day</b>
                            <div class="dnevnik-lesson">
                                <span class="js-rt_licey-dnevnik-subject">Algebra</span>
                                <span class="dnevnik-lesson__task">Exercise</span>
                            </div>
                        </article>
                    `);
                    document.querySelector('main').setAttribute('aria-busy', 'false');
                }, 180);
            </script>
        """)
        with (
            patch.object(eljur, "_eljur_page", return_value=nullcontext(self.page)),
            patch.object(eljur, "FIRST_ROWS_TIMEOUT_MS", 120),
        ):
            self.assertEqual(eljur.get_homework(True), ["Day, Algebra: ['Exercise']"])

    def test_homework_handles_full_document_week_navigation(self):
        lesson = """
            <article class="dnevnik-day">
                <b class="dnevnik-day__title">Day</b>
                <div class="dnevnik-lesson">
                    <span class="js-rt_licey-dnevnik-subject">Algebra</span>
                    <span class="dnevnik-lesson__task">{}</span>
                </div>
            </article>
        """
        with tempfile.TemporaryDirectory() as directory:
            current = Path(directory) / "week.html"
            target = Path(directory) / "week.-1.html"
            current.write_text(
                '<meta charset="utf-8"><a href="week.-1.html">следующая неделя</a>'
                + lesson.format("Current"),
                encoding="utf-8",
            )
            target.write_text(
                '<meta charset="utf-8"><span>следующая неделя</span>' + lesson.format("Next"),
                encoding="utf-8",
            )
            self.page.goto(current.as_uri())
            with patch.object(eljur, "_eljur_page", return_value=nullcontext(self.page)):
                self.assertEqual(eljur.get_homework(False), [
                    "Day, Algebra: ['Current']",
                    "Day, Algebra: ['Next']",
                ])

    def test_empty_weeks_can_transition_with_only_a_new_exact_week_label(self):
        self.page.set_content("""
            <a href="dnevnik/week.-1">следующая неделя</a>
            <main><h1>Текущая неделя</h1></main>
            <script>
                document.querySelector('a').onclick = event => {
                    event.preventDefault();
                    setTimeout(() => {
                        document.querySelector('h1').textContent = 'следующая неделя';
                    }, 160);
                };
            </script>
        """)
        with (
            patch.object(eljur, "_eljur_page", return_value=nullcontext(self.page)),
            patch.object(eljur, "FIRST_ROWS_TIMEOUT_MS", 120),
        ):
            self.assertEqual(eljur.get_homework(False), [])
        self.assertEqual(self.page.locator("h1").text_content(), "следующая неделя")

    def test_playwright_rejects_bad_cookie_fields_and_context_starts_clean(self):
        cookie = {
            "name": "synthetic",
            "value": "value",
            "domain": "example.test",
            "path": "/",
            "sameSite": "invalid",
        }
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "session.json"
            cache.write_text(json.dumps({"cookies": [cookie], "origins": []}), encoding="utf-8")
            with patch.object(eljur, "SESSION_PATH", cache):
                with eljur._new_context(self.browser) as context:
                    self.assertEqual(context.cookies(), [])

    def test_successful_login_survives_write_permission_failure(self):
        self.page.set_content('<label>Логин<input></label>')

        def login(page):
            page.set_content('<a href="#">Учёба</a>')

        with tempfile.TemporaryDirectory() as directory:
            blocked = Path(directory) / "blocked"
            blocked.touch()
            with patch.object(eljur, "SESSION_PATH", blocked / "session.json"):
                with patch.object(eljur, "_login", side_effect=login):
                    with self.assertLogs("mcp_eljur.eljur", level="WARNING"):
                        eljur._ensure_logged_in(self.page)
        self.assertTrue(self.page.get_by_role("link", name="Учёба").is_visible())


if __name__ == "__main__":
    unittest.main()
