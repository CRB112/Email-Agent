"""Unsubscribe tab with real Tk widgets and a fake Gmail account."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.agents.gmail import GmailAgent
from app.parser import parser
from app.services import unsubscribe as service
from appROOT import MainWindow
from tests.test_unsubscribe import message, public


@unittest.skipUnless(os.environ.get('EMAIL_AGENT_GUI_TESTS') == '1', 'Run with EMAIL_AGENT_GUI_TESTS=1 under a display or Xvfb')
class UnsubscribeGuiTests(unittest.TestCase):
    def test_scan_keep_unsubscribe_and_remember(self):
        with TemporaryDirectory() as directory:
            with patch.object(parser, 'USER_OPTIONS_DIR', Path(directory)), \
                 patch.object(parser, 'OPTIONS_FILE', Path(directory) / 'useroptions.json'):
                parser.saveUserOptions({'rules': []})
                app = MainWindow()
                app.withdraw()
                try:
                    agent = GmailAgent(Mock())
                    agent.mailbox_key = 'gmail:gui-test'
                    agent.list_destinations = AsyncMock(return_value={'Archive': 'archive'})
                    headers = [
                        message('deals@shop.example'), message('deals@shop.example', days=1),
                        message('keep@club.example'),
                        message('mail@b.example', header='<mailto:leave@b.example>', post=''),
                        message('web@c.example', header='<https://c.example/u>', post=''),
                        message('friend@home.example', header=''),
                    ]
                    agent.get_list_headers = AsyncMock(return_value=headers)
                    agent.send_unsubscribe_email = AsyncMock()
                    app.email_agent = agent
                    app.worker.register_resource(agent)
                    app.show_page('Main')
                    main = app.pages['Main']
                    tab = main.unsubscribe_tab

                    def wait_for(predicate):
                        deadline = time.monotonic() + 5
                        while not predicate():
                            if time.monotonic() >= deadline:
                                self.fail('GUI operation timed out')
                            app.update()
                            time.sleep(0.01)

                    main.notebook.select(tab)
                    tab.scan()
                    self.assertEqual(str(main.logout_button.cget('state')), 'disabled')
                    wait_for(lambda: not tab.busy)
                    self.assertEqual(str(main.logout_button.cget('state')), 'normal')
                    senders = [tab.rows[row].sender for row in tab.tree.get_children()]
                    self.assertEqual(senders[0], 'deals@shop.example')
                    self.assertEqual(len(senders), 4)

                    keep_row = next(row for row, item in tab.rows.items() if item.sender == 'keep@club.example')
                    tab.tree.selection_set(keep_row)
                    tab.keep_selected()
                    self.assertNotIn('keep@club.example', [item.sender for item in tab.subscriptions])
                    self.assertEqual(parser.loadUserOptions()['unsubscribe_keep'], ['keep@club.example'])
                    self.assertIn('3 listed', tab.unsubscribe_button.cget('text'))

                    post = Mock(return_value=Mock(status_code=200))
                    real = service.unsubscribe

                    def fake_unsubscribe(agent, items, cancel, report):
                        return real(agent, items, cancel, report, http_post=post, resolve=public)

                    with patch('app.widgets.unsubscribe_tab.messagebox.askyesno', side_effect=[True, False]) as ask, \
                         patch('app.widgets.unsubscribe_tab.unsubscribe', fake_unsubscribe), \
                         patch('app.widgets.unsubscribe_tab.webbrowser.open') as browser:
                        tab.unsubscribe()
                        wait_for(lambda: not tab.busy)
                    self.assertIn('1 will be done by sending an unsubscribe email', ask.call_args_list[0].args[1])
                    browser.assert_not_called()
                    post.assert_called_once_with('https://list.example/u?id=1')
                    agent.send_unsubscribe_email.assert_awaited_once_with('leave@b.example', 'unsubscribe', 'unsubscribe')
                    status = {item.sender: item.status for item in tab.subscriptions}
                    self.assertEqual(status, {'deals@shop.example': 'done', 'mail@b.example': 'done',
                                              'web@c.example': 'manual'})
                    history = parser.loadUserOptions()['unsubscribed']
                    self.assertEqual(set(history), {'deals@shop.example', 'mail@b.example'})
                    self.assertEqual(str(tab.unsubscribe_button.cget('state')), 'disabled')

                    # A rescan hides kept and already-unsubscribed senders.
                    tab.scan()
                    wait_for(lambda: not tab.busy)
                    self.assertEqual([item.sender for item in tab.subscriptions], ['web@c.example'])
                finally:
                    app.close()
                    app.worker.thread.join(5)
                    if app.winfo_exists():
                        app._poll_worker()
