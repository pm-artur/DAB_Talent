import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crm_tasks as ct

BLOCK = (
    "Название: Путь до записи\n"
    "Направление: Практика\n"
    "Цель: Упростить запись с телефона.\n"
    "Условие: Кнопка ведёт на общую страницу.\n"
    "Результат: Одно изменение и способ проверки."
)


class Convert(unittest.TestCase):
    def test_client_linked_accepted_but_only_visible(self):
        # задача привязана к гостю и к сделке, в заголовке и заметках имя и телефон гостя
        t = {
            "id": "a1",
            "title": "Перезвонить Марии Ивановой по сделке",
            "clientId": 99,
            "dealId": 7,
            "links": [{"entity": "clients", "id": 99}],
            "notes": "Гость: Мария Иванова +79990001122\n" + BLOCK,
            "responsible": "owner",
        }
        item, why = ct.convert(t)
        self.assertTrue(item, why)
        self.assertEqual(item["id"], "crm_a1")
        self.assertEqual(item["group"], 1)
        self.assertEqual(item["title"], "Путь до записи")
        blob = " ".join(str(item[f]) for f in ("title", "goal", "brief", "result"))
        for leak in ("Мария", "Иванов", "Перезвонить", "сделк", "79990001122", "+7999"):
            self.assertNotIn(leak, blob)

    def test_no_block_skipped(self):
        self.assertIsNone(ct.convert({"id": "x", "notes": "просто сделать"})[0])

    def test_missing_title_skipped(self):
        t = {"id": "x", "notes": BLOCK.split("\n", 1)[1]}
        item, why = ct.convert(t)
        self.assertIsNone(item)
        self.assertIn("название", why.lower())

    def test_phone_in_block_skipped(self):
        t = {"id": "x", "notes": BLOCK + " +7 900 000 11 22"}
        self.assertIsNone(ct.convert(t)[0])

    def test_email_in_block_skipped(self):
        t = {"id": "x", "notes": BLOCK + " pishi на mail@example.com"}
        self.assertIsNone(ct.convert(t)[0])

    def test_groups(self):
        for word, g in (("Аналитика", 0), ("Практика", 1), ("Инициатива", 2)):
            t = {"id": "x", "notes": BLOCK.replace("Направление: Практика", "Направление: " + word)}
            self.assertEqual(ct.convert(t)[0]["group"], g, word)

    def test_bad_group_skipped(self):
        t = {"id": "x", "notes": BLOCK.replace("Практика", "Продажи")}
        self.assertIsNone(ct.convert(t)[0])

    def test_too_long_title_skipped(self):
        t = {"id": "x", "notes": BLOCK.replace("Путь до записи", "П" * 60)}
        self.assertIsNone(ct.convert(t)[0])

    def test_bad_id_skipped(self):
        self.assertIsNone(ct.convert({"id": "плохой id", "notes": BLOCK})[0])


class Perms(unittest.TestCase):
    def make(self, perms, role="employee"):
        c = ct.CrmTasks("https://x", "talent-bot", "pw", lambda *a: None)
        seq = [{"unlocked": True}, {"token": "T"}, {"user": {"role": role, "perms": perms}}]
        c.get = lambda path, body=None: seq.pop(0)
        return c

    def test_view_ok(self):
        c = self.make({"tasks": 1})
        c.sign_in()
        self.assertFalse(c.off)

    def test_own_ok(self):
        c = self.make({"tasks": 3})
        c.sign_in()
        self.assertFalse(c.off)

    def test_edit_rejected(self):
        c = self.make({"tasks": 2})
        self.assertRaises(ct.CrmError, c.sign_in)
        self.assertTrue(c.off)

    def test_other_section_rejected(self):
        c = self.make({"tasks": 1, "clients": 1})
        self.assertRaises(ct.CrmError, c.sign_in)
        self.assertTrue(c.off)

    def test_role_rejected(self):
        c = self.make({"tasks": 1}, role="admin")
        self.assertRaises(ct.CrmError, c.sign_in)
        self.assertTrue(c.off)


class ReadChunks(unittest.TestCase):
    def test_streaming_any_chunk(self):
        class R:
            def __init__(s, b, n):
                s.b, s.n = b, n

            def read(s, _):
                x, s.b = s.b[: s.n], s.b[s.n:]
                return x

        j = '{"version":1,"clients":[],"tasks":[{"id":"a1"}],"calls":[1]}'.encode()
        for n in range(1, 80):
            self.assertEqual(ct.read_tasks(R(j, n))[0]["id"], "a1")

    def test_clients_tripwire(self):
        class R:
            def __init__(s, b):
                s.b = b

            def read(s, _):
                x, s.b = s.b, b""
                return x

        self.assertRaises(ct.CrmError, ct.read_tasks, R(b'{"clients":[{"id":1}],"tasks":[]}'))


class Visible(unittest.TestCase):
    def test_raw_task_full_text_phone_removed(self):
        t = {"id": "z9", "title": "Разбор лидов", "notes": "Звони гостю +7 999 000-11-22, почта a@b.ru\nСобери источники."}
        v = ct.visible(t)
        self.assertEqual(v["id"], "crm_z9")
        self.assertEqual(v["title"], "Разбор лидов")
        self.assertIn("Собери источники.", v["text"])
        self.assertNotIn("999", v["text"])
        self.assertNotIn("a@b.ru", v["text"])
        self.assertIn("[скрыто]", v["text"])

    def test_no_notes_uses_title(self):
        v = ct.visible({"id": "n1", "title": "Только заголовок", "notes": ""})
        self.assertEqual(v["text"], "Только заголовок")

    def test_bad_id_skipped(self):
        self.assertIsNone(ct.visible({"id": "a/b", "title": "x"}))

    def test_load_returns_pool_with_all_open(self):
        class Fake(ct.CrmTasks):
            def __init__(self): self.token="t"; self.seen=None; self.next_full=0; self.full=3600; self.every=60
            def sign_in(self): pass
            def get(self, path, body=None): return {"notifs": []}
            def request(self, path, body=None):
                import io
                rows = [
                    {"id": "a1", "title": "С блоком", "notes": BLOCK},
                    {"id": "a2", "title": "Без блока", "notes": "просто текст"},
                    {"id": "a3", "title": "Закрыта", "notes": "x", "done": True},
                ]
                import json
                class R:
                    def __init__(s): s.b=json.dumps({"tasks": rows}).encode()
                    def __enter__(s): return s
                    def __exit__(s,*a): pass
                    def read(s,n=-1):
                        x, s.b = s.b, b""
                        return x
                return R()
        tasks, pool, skipped = Fake().load()
        self.assertEqual(set(pool), {"crm_a1", "crm_a2"})  # обе открытые, закрытая нет
        self.assertIn("crm_a1", tasks)  # с блоком попала и в пул выбора
        self.assertEqual(set(tasks), {"crm_a1"})



if __name__ == "__main__":
    unittest.main()
