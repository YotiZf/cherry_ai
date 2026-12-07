# PDF Reconstruction

Open **Study → PDF Reconstruction…**. Select one or more PDF, PNG, JPEG or TIFF files. Leave **Pages** blank to process every page or enter a range such as `1, 3-5`. For Tesseract, enter installed language codes like `eng+deu`. The automatic setting tries English and German where installed. RapidOCR uses its bundled language model.

- **Searchable PDF** keeps the page appearance and adds invisible text where OCR finds scanned text.
- **Clean PDF** replaces high-confidence OCR regions with digital text. Review the side-by-side preview before saving. Scientific mode retains the scanned appearance so symbols, equations and figures remain visible in their original form.
- **Editable DOCX** includes a page reference image and editable text. Native PDF spans retain detected bold, italic and superscripts. Complex tables, equations and column layouts may need manual reconstruction.

Select a page to review it. Edit OCR lines and click **Apply corrections and refresh preview**. **OCR review model** optionally sends up to four uncertain crops from the current page to the selected model after confirmation. Suggestions are for manual review. Local-only routing still applies.

Use **Save As** to choose a new output file or batch directory. Cherry writes a quality report beside each output. The report checks PDF rendering, text extraction, numerical consistency against extracted input, and OCR confidence. It does not certify OCR against the source image or verify DOCX rendering or complex layout.

Cherry saves scanned pages in the workspace so **Scan / resume** can reuse them when the source and OCR settings match. Pause and cancellation take effect at page boundaries. The source file is preserved. Exported PDFs can open directly in Study for lessons or explained PDF export and can be attached like other PDFs.

Dependencies are listed in the main requirements file. Reconstruction needs PyMuPDF and Pillow, DOCX export needs python-docx, and scanned pages need RapidOCR or Tesseract with pytesseract and the desired language packs. Install the project requirements with `python -m pip install -r requirements.txt`.
