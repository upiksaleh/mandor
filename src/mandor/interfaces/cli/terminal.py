def plain(text: str) -> str:
    """Drop what a terminal would act on instead of show."""
    return "".join(character for character in text if character.isprintable() or character == "\t")
