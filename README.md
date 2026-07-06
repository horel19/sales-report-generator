# Sales Report Generator

Automated weekly sales report generator. Reads sales data from a CSV file or Google Sheet,
processes it with pandas, generates a formatted PDF report with reportlab, and emails it
on a schedule via APScheduler — so a small business owner gets a sales summary in their
inbox without lifting a finger.

## Stack
- Python (managed with `uv`)
- pandas — data processing
- reportlab — PDF generation
- smtplib — email delivery
- APScheduler — scheduling
- pydantic / pydantic-settings — config & data validation
- google-genai — optional LLM-powered insights
- Google Sheets API — optional data source

## Setup
\`\`\`bash
uv sync
cp .env.example .env  # fill in your own values
\`\`\`

## Usage
_TBD as features are built._
