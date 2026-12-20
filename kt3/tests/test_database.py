"""Восстановление соединения с PostgreSQL после обрыва."""

import unittest
import uuid

import psycopg

from fkn_assistant.applications.database import Database
from fkn_assistant.applications.deadlines import DeadlineStore
from fkn_assistant.applications.forms import DSN


class ReconnectTests(unittest.TestCase):
    def setUp(self):
        """Создаёт отдельную таблицу или пропускает тест без учебной базы."""
        try:
            self.admin = psycopg.connect(DSN, autocommit=True, connect_timeout=3)
        except psycopg.OperationalError:
            self.skipTest("Локальный PostgreSQL недоступен")
        self.addCleanup(self.admin.close)
        self.table = "test_" + uuid.uuid4().hex
        self.admin.execute(f"create table {self.table} (value int)")
        self.addCleanup(self.admin.execute, f"drop table {self.table}")
        self.db = Database(DSN)
        self.addCleanup(self.db.close)

    def pid(self):
        """Возвращает номер серверного процесса текущего соединения."""
        return self.db.execute("select pg_backend_pid()").fetchone()[0]

    def drop(self, pid):
        """Обрывает соединение со стороны базы, как при её остановке."""
        self.admin.execute("select pg_terminate_backend(%s, 2000)", (pid,))

    def insert(self, value):
        """Добавляет строку через проверяемое соединение."""
        self.db.execute(f"insert into {self.table} values (%s)", (value,))

    def values(self):
        """Читает сохранённые строки через независимое соединение."""
        rows = self.admin.execute(f"select value from {self.table} order by value")
        return [value for (value,) in rows]

    def test_next_operation_reconnects(self):
        """Следующий запрос после обрыва проходит с первого раза и пишет одну строку."""
        before = self.pid()
        self.drop(before)
        self.insert(1)
        self.assertEqual(self.values(), [1])
        after = self.pid()
        self.assertNotEqual(after, before)
        self.assertEqual(self.pid(), after)
        self.assertEqual(
            self.db.execute("show statement_timeout").fetchone(), ("2500ms",)
        )

    def test_transaction_starts_on_new_connection(self):
        """Новая транзакция после обрыва открывается на рабочем соединении."""
        self.drop(self.pid())
        with self.db.transaction():
            self.insert(1)
            self.insert(2)
        self.assertEqual(self.values(), [1, 2])

    def test_loss_inside_transaction_saves_nothing(self):
        """При обрыве внутри транзакции её вторая часть не пишется отдельно."""
        with self.assertRaises(psycopg.OperationalError):
            with self.db.transaction():
                self.insert(1)
                self.drop(self.pid())
                with self.assertRaises(psycopg.OperationalError):
                    self.insert(2)
                self.insert(3)
        self.assertEqual(self.values(), [])
        self.insert(4)
        self.assertEqual(self.values(), [4])

    def test_interrupted_query_is_not_repeated(self):
        """Запрос, оборванный во время выполнения, возвращает ошибку без повтора."""
        with self.assertRaises(psycopg.OperationalError):
            self.db.execute("select pg_terminate_backend(pg_backend_pid())")
        self.insert(1)
        self.assertEqual(self.values(), [1])

    def test_sql_error_keeps_connection(self):
        """Ошибка запроса не приводит к переподключению."""
        before = self.pid()
        with self.assertRaises(psycopg.errors.UndefinedTable):
            self.db.execute("select * from missing_table")
        self.assertEqual(self.pid(), before)

    def test_store_survives_reconnect(self):
        """Хранилище, созданное до обрыва, продолжает читать дедлайны."""
        store = DeadlineStore(self.db)
        self.drop(self.pid())
        self.assertEqual(store.list(self.table), [])

    def test_closed_database_stays_closed(self):
        """После остановки сервера соединение само не открывается."""
        self.db.close()
        with self.assertRaises(psycopg.OperationalError):
            self.insert(1)
        self.assertEqual(self.values(), [])


if __name__ == "__main__":
    unittest.main()
