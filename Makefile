PDF_ENGINE = xelatex
PANDOC_OPTS = --pdf-engine=$(PDF_ENGINE) -V lang=fr -V geometry:margin=2.5cm -V papersize=a4

RESUME.pdf: RESUME.org
	pandoc $< -o $@ $(PANDOC_OPTS)

RESUME.pptx: RESUME.org
	pandoc $< -o $@

pdf: RESUME.pdf

pptx: RESUME.pptx

clean:
	rm -f RESUME.pdf RESUME.pptx

.PHONY: pdf pptx clean
