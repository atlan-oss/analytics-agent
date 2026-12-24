release: minor

- It opens Excel files (`.xlsx` and `.xlsm`), so you can ask a question of the workbook you already have. Each sheet
  becomes a table, and a title above it, merged headers and empty rows and columns are taken care of.
- It tells you what could make a number from a workbook wrong: hidden sheets and rows, error cells, two currencies in one
  column, and formulas whose result was never stored, which it leaves out and never counts as zero.
- When it can't read a spreadsheet, such as an older `.xls`, a Numbers file or one with a password, it says what to do.
