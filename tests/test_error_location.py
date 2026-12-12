from signalflex.error_location import error_location


def test_diagnostic_locations_do_not_include_secret_messages_or_locals():
    secret = 'private-provider-key-and-message'
    try:
        raise TypeError(secret)
    except TypeError as error:
        result = error_location(error)
    assert 'test_error_location.py:' in result
    assert 'test_diagnostic_locations' in result
    assert secret not in result
    assert 'raise TypeError' not in result


def test_exception_without_traceback_is_safe():
    assert error_location(RuntimeError('secret')) == 'no traceback'
