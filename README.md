# Slip Bill Reader (free, no AI API)

## Install (oru thadavai)
1. Python 3.10+ install pannunga
2. Tesseract OCR install pannunga
   - Windows: https://github.com/UB-Mannheim/tesseract/wiki  (install la "Tamil" language select pannunga)
   - Ubuntu: sudo apt install tesseract-ocr tesseract-ocr-tam
3. pip install -r requirements.txt

## Run
streamlit run app.py
Browser la open aagum. Bill photo upload -> check -> Save -> Excel download.

## Notes
- Clear, straight, good-light photo = better accuracy
- Handwritten bills ku idhu sariyaa work aagaadhu (printed/typed slips ku mattum)
- Edhavadhu thappaa vandhaa table la direct ah correct pannalaam


## Licence (seller)
1. Oru thadavai: `python license_tool.py init` -> license_private.pem backup pannunga, license.py commit pannunga, apram build.
2. Customer app open panna "computer ID" kaattum, adha anuppuvaanga.
3. `python license_tool.py make <ID> "Shop name" --days 365` -> vara key-a customer ku anuppunga.
