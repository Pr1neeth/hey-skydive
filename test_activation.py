"""Windows-only tests. No microphone, real keystrokes or Skydive launch."""
import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

module = runpy.run_path(str(Path(__file__).with_name("HeySkydive.pyw")))
App = module["App"]


class ActivationTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0.0
        self.pending = []
        self.window = Mock(return_value=123)
        self.send = Mock(return_value=True)
        self.launch = Mock()
        replacements = dict(
            taskbar_window=self.window,
            send_voice_shortcut=self.send,
            os=Mock(startfile=self.launch),
            time=Mock(monotonic=lambda: self.clock),
        )
        context = patch.dict(App.activate.__globals__, replacements)
        context.start()
        self.addCleanup(context.stop)
        self.app = App.__new__(App)
        self.app.root = Mock()
        self.app.root.after.side_effect = lambda ms, cb: self.pending.append((ms, cb))
        self.app.paused = self.app.busy = False
        self.app.show = Mock()
        self.app.msg = Mock()

    def drain(self):
        while self.pending:
            ms, cb = self.pending.pop(0)
            self.clock += ms / 1000
            self.assertLess(self.clock, 25)
            cb()

    def test_running_app(self):
        self.app.activate(False)
        self.launch.assert_not_called()
        self.send.assert_called_once_with()

    def test_cold_start_and_duplicate_wake(self):
        self.window.side_effect = lambda: 123 if self.clock >= 1 else None
        self.app.activate(False)
        self.app.activate(False)
        self.send.assert_not_called()
        self.drain()
        self.launch.assert_called_once_with(module["SKYDIVE_APP"])
        self.send.assert_called_once_with()
        self.assertGreaterEqual(self.clock, 2)

    def test_timeout(self):
        self.window.return_value = None
        self.app.activate(False)
        self.drain()
        self.launch.assert_called_once()
        self.send.assert_not_called()
        self.app.show.assert_called_once()

    def test_pause_cancels_pending_launch(self):
        self.window.return_value = None
        self.app.activate(False)
        self.app.paused = True
        self.window.return_value = 123
        self.drain()
        self.send.assert_not_called()

    def test_shortcut_sequence(self):
        shortcut = module["send_voice_shortcut"]
        send_input = Mock(return_value=6)
        with patch.dict(shortcut.__globals__, held_keys=lambda: ""), patch(
            "ctypes.windll.user32.SendInput", send_input
        ):
            self.assertTrue(shortcut())
        keys = [(k.payload.key.vk, k.payload.key.flags) for k in send_input.call_args.args[1]]
        self.assertEqual(keys, [(17, 0), (16, 0), (32, 0), (32, 2), (16, 2), (17, 2)])


if __name__ == "__main__":
    unittest.main()
