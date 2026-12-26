"""Iterate object rows in a JSON array with bounded buffering."""

import json


def json_array_rows(handle, chunk_size=65536):
    """Count large committed JSON tables with memory bounded to one row."""
    decoder = json.JSONDecoder()
    buffer, position, eof = "", 0, False
    started = False
    separator = False
    allow_end = True
    while True:
        while position < len(buffer) and buffer[position].isspace():
            position += 1
        if position == len(buffer):
            more = handle.read(chunk_size)
            if not more:
                if started:
                    raise ValueError("Truncated JSON observation table")
                return
            buffer, position = more, 0
            continue
        if not started:
            if buffer[position] != "[":
                return  # A metadata object is not an observation table.
            started = True
            position += 1
            continue
        if buffer[position] == "]":
            if not allow_end:
                raise ValueError("Trailing comma in JSON observation table")
            if (buffer[position + 1 :] + handle.read()).strip():
                raise ValueError("Trailing JSON observation data")
            return
        if buffer[position] == ",":
            if not separator:
                raise ValueError("Unexpected comma in JSON observation table")
            position += 1
            separator, allow_end = False, False
            continue
        if separator:
            raise ValueError("Missing comma in JSON observation table")
        try:
            row, end = decoder.raw_decode(buffer, position)
        except json.JSONDecodeError:
            if eof:
                raise ValueError("Malformed JSON observation table")
            more = handle.read(chunk_size)
            eof = not more
            buffer, position = buffer[position:] + more, 0
            if len(buffer) > 32_000_000:
                raise ValueError("Oversized JSON observation row")
            continue
        if not isinstance(row, dict):
            raise ValueError("Expected JSON observation object")
        yield row
        position = end
        separator, allow_end = True, True
