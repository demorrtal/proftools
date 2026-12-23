/**
 * Google Apps Script для интеграции Telegram-бота ПРОФ.ИСПО
 * с таблицей учёта служебных записок и папкой на Google Диске.
 *
 * Структура таблицы (1-й лист):
 *   A: номер | B: На что | C: от Дата | D: на Дата | E: кабинет | F: ссылка
 *
 * Инструкция по установке:
 * 1. Откройте таблицу Google Sheets -> Расширения -> Apps Script.
 * 2. Удалите всё содержимое файла Code.gs и вставьте этот код.
 * 3. Сохраните (Ctrl+S / Cmd+S).
 * 4. Нажмите "Начать развертывание" -> "Новое развертывание".
 *    - Тип: Веб-приложение (Web app)
 *    - Запуск от имени: Меня (Me)
 *    - У кого есть доступ: Все (Anyone)
 * 5. Нажмите "Развернуть", выдайте разрешения и скопируйте URL веб-приложения.
 * 6. Добавьте этот URL в файл .env бота:
 *    MEMO_SCRIPT_URL=https://script.google.com/macros/s/.../exec
 */

const SPREADSHEET_ID = "15mhMtSCIKd62Yn_ppGDzVrolk9FcHPGg_1YP-yA23GE";
const FOLDER_ID = "1FntsffxGxbkRcNEjz9s2z6Qyr4sDk3mo";
// ID папки на Google Диске для сохранения протоколов собраний
const PROTOCOL_FOLDER_ID = "1_kA-S84j46re6mJrsqJg7iGB36cQBU6f";
// Необязательный секретный ключ (если зададите здесь — укажите такой же в .env как MEMO_SCRIPT_SECRET)
const SECRET_TOKEN = "";

function jsonResponse(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function getNextMemoNumber(sheet) {
  const lastRow = sheet.getLastRow();
  if (lastRow < 1) {
    return 1;
  }
  const values = sheet.getRange(1, 1, lastRow, 1).getValues();
  for (let i = values.length - 1; i >= 0; i--) {
    const raw = values[i][0];
    if (raw === "" || raw === null || raw === undefined) {
      continue;
    }
    const num = parseInt(String(raw).replace(/[^\d]/g, ""), 10);
    if (!isNaN(num)) {
      return num + 1;
    }
  }
  return 1;
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  try {
    lock.waitLock(20000);
    const data = JSON.parse(e.postData.contents || "{}");

    if (SECRET_TOKEN && data.secret !== SECRET_TOKEN) {
      return jsonResponse({ ok: false, error: "Invalid secret token" });
    }

    const sheet = SpreadsheetApp.openById(SPREADSHEET_ID).getSheets()[0];
    const action = data.action || "";

    if (action === "get_next_number") {
      const nextNum = getNextMemoNumber(sheet);
      return jsonResponse({ ok: true, next_number: nextNum });
    }

    if (action === "upload_and_log") {
      const number = data.number || getNextMemoNumber(sheet);
      const purpose = data.purpose || "";
      const dateStr = data.date || Utilities.formatDate(new Date(), "Europe/Moscow", "dd.MM.yyyy");
      const targetDate = data.target_date || "";
      const room = data.room || "";
      const filename = data.filename || ("Служебная_записка_" + number + ".docx");
      const fileBase64 = data.file_base64 || "";

      if (!fileBase64) {
        return jsonResponse({ ok: false, error: "Missing file_base64" });
      }

      const bytes = Utilities.base64Decode(fileBase64);
      const blob = Utilities.newBlob(
        bytes,
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename
      );

      const folder = DriveApp.getFolderById(FOLDER_ID);
      const file = folder.createFile(blob);
      try {
        file.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
      } catch (shareErr) {}
      const fileUrl = file.getUrl();

      // Столбцы: номер | На что | от Дата | на Дата | кабинет | ссылка
      sheet.appendRow([number, purpose, dateStr, targetDate, room, fileUrl]);

      return jsonResponse({
        ok: true,
        number: number,
        file_url: fileUrl,
        file_id: file.getId()
      });
    }

    if (action === "upload_protocol") {
      const filename = data.filename || ("Протокол_" + Utilities.formatDate(new Date(), "Europe/Moscow", "dd.MM.yyyy") + ".docx");
      const fileBase64 = data.file_base64 || "";
      if (!fileBase64) {
        return jsonResponse({ ok: false, error: "Missing file_base64" });
      }
      const bytes = Utilities.base64Decode(fileBase64);
      const blob = Utilities.newBlob(
        bytes,
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename
      );
      const targetFolderId = PROTOCOL_FOLDER_ID || FOLDER_ID;
      let folder;
      try {
        folder = DriveApp.getFolderById(targetFolderId);
      } catch (folderErr) {
        const email = Session.getEffectiveUser().getEmail() || "аккаунт скрипта";
        return jsonResponse({
          ok: false,
          error: "Нет доступа к папке протоколов (" + targetFolderId + ") у аккаунта " + email + ". Выдайте этому аккаунту права Редактора на папку."
        });
      }
      const file = folder.createFile(blob);
      try {
        file.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
      } catch (shareErr) {}
      return jsonResponse({
        ok: true,
        file_url: file.getUrl(),
        file_id: file.getId()
      });
    }

    return jsonResponse({ ok: false, error: "Unknown action: " + action });
  } catch (err) {
    return jsonResponse({ ok: false, error: String(err) });
  } finally {
    lock.releaseLock();
  }
}

function doGet() {
  return jsonResponse({ ok: true, status: "ProfTools Memo Script is running" });
}
