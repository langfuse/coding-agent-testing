import re

def extract(text):
    matches = re.findall(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", text)
    return matches[:1]
