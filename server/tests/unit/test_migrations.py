from rolewatch import migrations


def test_migrations_are_numbered_in_a_row():
    # Two branches that claim the same number, or one that skips a number, would leave an upgrade unapplied forever:
    # the database records only the highest version it reached.
    numbers = [number for number, _ in migrations.MIGRATIONS]
    assert numbers == list(range(numbers[0], numbers[0] + len(numbers)))
