"""Shared argument handling for native tool commands."""


def without_separator(arguments):
    return arguments[1:] if arguments[:1] == ["--"] else arguments
