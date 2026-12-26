"""The database in memory of the tests stays, however many threads use the database."""
import threading

from sqlalchemy import text

from core.database import engine


def test_other_threads_never_take_the_tables_of_this_one():
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE stays_here (id INTEGER)"))
    try:
        ready = threading.Barrier(12)

        def use():
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
                ready.wait(10)

        threads = [threading.Thread(target=use) for _ in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        with engine.connect() as connection:
            assert connection.execute(text("SELECT count(*) FROM stays_here")).scalar() == 0
    finally:
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS stays_here"))
