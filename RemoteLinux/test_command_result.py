from unittest import TestCase, mock
from .command_result import read_result


def stream(output=b'ok', code=0, error=b''):
    channel = mock.Mock()
    channel.recv_ready.side_effect = [True, False, False]
    channel.recv_stderr_ready.side_effect = [True, False, False]
    channel.recv.return_value = output
    channel.recv_stderr.return_value = error
    channel.exit_status_ready.return_value = True
    channel.recv_exit_status.return_value = code
    return mock.Mock(channel=channel)


class ChannelTests(TestCase):
    def test_exit_independent_of_output(self):
        for code in (0, 7, -1):
            result = read_result(stream(b'data', code, b'warn').channel, 10, float('inf'))
            self.assertEqual(result, (None if code < 0 else code, 'data', 'warn'))

    def test_timeout(self):
        channel = stream().channel
        with self.assertRaises(TimeoutError):
            read_result(channel, 1, 0)
        channel.close.assert_called_once_with()
