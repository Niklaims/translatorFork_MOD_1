"""Regression: Ctrl+C не должен выглядеть как «Критическая Ошибка».

Стандартный обработчик SIGINT бросает KeyboardInterrupt в произвольной точке
главного потока — в том числе внутри обработчиков Qt (например,
`ApplicationWithContext.eventFilter`). PyQt передаёт такое исключение в
sys.excepthook (main.global_excepthook), и вместо выхода пользователь получал
диалог «Критическая Ошибка Приложения» и аварийный просмотрщик.

Фикс состоит из двух частей:
* `main.install_sigint_handler` превращает Ctrl+C в `app.quit()`, так что
  KeyboardInterrupt обычно вообще не возникает;
* `main.global_excepthook` трактует дошедший KeyboardInterrupt как штатное
  завершение (без диалога и эскалации).
"""
import os
import signal
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6 import QtWidgets  # noqa: E402

import main  # noqa: E402


class _FakeApp:
    def __init__(self):
        self.quit_calls = 0

    def quit(self):
        self.quit_calls += 1


class SigintGracefulShutdownTests(unittest.TestCase):
    def setUp(self):
        self._saved_handler = signal.getsignal(signal.SIGINT)

    def tearDown(self):
        signal.signal(signal.SIGINT, self._saved_handler)

    def test_install_sigint_handler_quits_app(self):
        app = _FakeApp()

        self.assertTrue(main.install_sigint_handler(app))

        handler = signal.getsignal(signal.SIGINT)
        self.assertIsNotNone(handler)
        handler(signal.SIGINT, None)
        self.assertEqual(app.quit_calls, 1)

    def test_global_excepthook_keyboard_interrupt_quits_without_escalation(self):
        app = _FakeApp()

        with patch.object(QtWidgets.QApplication, "instance", return_value=app), \
                patch.object(main, "_escalate_to_emergency_shutdown") as escalate:
            main.global_excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)

        self.assertEqual(app.quit_calls, 1)
        escalate.assert_not_called()

    def test_global_excepthook_keyboard_interrupt_without_app_does_not_raise(self):
        with patch.object(QtWidgets.QApplication, "instance", return_value=None), \
                patch.object(main, "_escalate_to_emergency_shutdown") as escalate:
            # Не должно бросать и не должно уходить в аварийный просмотрщик.
            main.global_excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)

        escalate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
