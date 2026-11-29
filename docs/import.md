# Importing inventory from CSV, Excel or text files

**Inventory → Import** (admins and managers) reads a `.csv`, `.xlsx` or `.txt` file and shows a
**preview** first: every row, what it will become, and any problems. Nothing is saved until you
press **Import**. Rows with errors are skipped; you can fix them in the file and upload it again.

Every imported item gets a normal "created" entry in the audit log (with the file name), and the
import itself is logged too.

Example files are in [`examples/import/`](../examples/import/), and the import page has an Excel
and a CSV template to download.

## What is needed and what can wait

Only the **name** is required. Everything else can be filled in now, or later.

| Column | Needed? | Meaning | Also understood (examples) |
|---|---|---|---|
| `name` | **required** | What the item is | Názov, Položka, Item, Product, Tovar |
| `quantity` | recommended (default 1) | How many pieces | Množstvo, Počet, Ks, Mn., Qty, Pcs |
| `category` | recommended | e.g. Audio, Liturgy, Furniture | Kategória, Skupina, Group |
| `location` | recommended | Where it is kept | Umiestnenie, Miesto, Miestnosť, Room |
| `supplier` | from the invoice | Shop or company | Dodávateľ, Predajca, Vendor, Seller |
| `invoice_number` | from the invoice | Invoice number | Faktúra, Číslo faktúry, Doklad, VS, Invoice no |
| `purchase_date` | from the invoice | Date bought / acquired | Dátum, Dátum nákupu, Dátum vystavenia, Invoice date |
| `unit_value` | from the invoice | Price of **one** piece, € | Cena, Cena za ks, J. cena, Jednotková cena, Unit price |
| `total_value` | from the invoice | Line total, € (price per piece is worked out from it if missing) | Spolu, Celkom, Cena spolu, Suma, Total, Amount |
| `serial_number` | from the invoice | Serial number | Výrobné číslo, Sériové číslo, S/N, SN |
| `condition` | later (default good) | good, fair, damaged, broken, missing | Stav — also dobrý, zachovalý, poškodený, pokazený, chýba |
| `description` | later | Notes | Popis, Poznámka, Notes |
| `acquisition` | later (default purchase) | purchase, donation, other | Nadobudnutie — also kúpa, dar, iné |
| `donor` | later | Who donated it | Darca |
| `useful_life_years` | later | Years for depreciation, 0 = none | Životnosť |
| `reservable` | later (default yes) | Can it be borrowed? yes/no | Rezervovateľné — also áno/nie, 1/0, x |
| `kind` | later (default item) | item or space (room) | Typ záznamu |
| `id` | only for updates | Inventory number of an existing item | |

Rules the importer follows:

- Headers can be in **any order**, **English or Slovak**, with or without diacritics, upper or lower
  case. Words like *EUR*, *s DPH*, *bez DPH*, *incl. VAT* in a header are ignored, so
  `Cena za ks s DPH (EUR)` is the price per piece. Columns it doesn't know (e.g. `DPH %`) are listed
  as ignored.
- The header **doesn't have to be the first row**. Title lines above the table (invoice number,
  supplier address) are skipped.
- Numbers: `1 234,50 €`, `1234,50`, `1,234.50` and `1234.5` all work.
- Dates: `14.03.2026`, `14. 3. 2026`, `14/03/2026`, `2026-03-14` and real Excel date cells.
- CSV and TXT files can be separated by `;`, `,`, tab or `|` (detected automatically), in UTF-8 or
  the Windows Central European encoding (cp1250) that older Excel uses for Slovak.
- A `.txt` file with **one name per line and no header** is a plain list of item names.
- Old `.xls` files are not read: in Excel use *Save as → Excel Workbook (.xlsx)* or CSV.
- Up to 5 000 rows per file.
- A serial number that another item already has is flagged as a warning, so you notice when the
  same invoice is imported twice.

### Same values for every row

An invoice prints the supplier, invoice number and date once at the top, not on every line. The
upload form has optional fields for **supplier, invoice number, date, category and location**. They
fill only the cells that are empty in the file.

## From a PDF invoice

1. Convert the invoice's item table to a spreadsheet. Any of these work:
   - Open the PDF in **Excel** (*Data → Get Data → From File → From PDF*) and pick the table.
   - Copy the table from the PDF into Excel or LibreOffice Calc.
   - An online PDF-to-Excel converter.
   - Ask an AI assistant, for example:
     > Turn the line items of this invoice into a CSV with the columns
     > `name;quantity;unit_value;total_value;serial_number`. Use a semicolon as separator and a
     > decimal comma. One row per invoice line, no totals, no shipping or VAT rows.
2. Delete rows that aren't items: subtotal, VAT, shipping, discount.
3. Upload the file, fill in the supplier, invoice number and date once on the upload form, and
   check the preview.

The minimum that is worth typing from an invoice is **name and quantity**. The price, date,
supplier and invoice number are what an auditor or insurer asks for, so add them when you have
the invoice in front of you. Location, condition, category and photos are usually easier to add
later, when you walk around with the phone app or the item in hand.

## Filling in details later

- One item: open it and press **Edit**.
- Many items: **Inventory → CSV** exports the list with an `id` column. Fill in the empty columns
  in Excel, save as CSV and import the file. A row with an `id` **updates** that item, and only the
  cells you filled in are changed; empty cells never erase anything. The preview shows exactly
  which items change. See [`07-update-later.csv`](../examples/import/07-update-later.csv).

## The example files

| File | Shows |
|---|---|
| [`01-minimal.csv`](../examples/import/01-minimal.csv) | The minimum: name and quantity |
| [`02-invoice-lines-sk.csv`](../examples/import/02-invoice-lines-sk.csv) | Lines from a Slovak invoice: `;` separator, decimal comma, a row with only the line total |
| [`03-all-columns.csv`](../examples/import/03-all-columns.csv) | Every column, including a donation |
| [`04-names-only.txt`](../examples/import/04-names-only.txt) | A plain list of names, no header |
| [`05-tab-separated.txt`](../examples/import/05-tab-separated.txt) | Tab-separated text with condition and location |
| [`06-invoice.xlsx`](../examples/import/06-invoice.xlsx) | An Excel invoice with title rows above the table |
| [`07-update-later.csv`](../examples/import/07-update-later.csv) | Adding supplier, invoice and price to items that already exist (change the ids to yours) |
