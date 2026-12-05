"""has_brand_evidence: the text ties a name to a brand by domain or promo code."""
import unicodedata

import pytest

from sponsor_service import has_brand_evidence, has_own_domain


@pytest.mark.parametrize('name,text', [
    ('Wise', 'Send money abroad at wise.com today.'),
    ('Wise', 'Go to trywise.com/show for a free transfer.'),
    ('Wise', 'Head to https://www.wise.com/podcast now.'),
    ('Wise', 'Visit wise dot com slash show.'),
    ('Wise', 'Visit WISE DOT COM today.'),
    ('Wise', 'Visit wise dot org for details.'),
    ('Wise', 'Visit wise.net for details.'),
    ('Wise', 'Visit wise .com for details.'),
    ('Wise', 'Use code WISE at checkout.'),
    ('Wise', 'Use promo code wise20 for ten percent off.'),
    ('Acme Tools', 'Go to acmetools.com today.'),
    ('Acme Tools', 'Use code acmetools for a discount.'),
    ('Wise', 'Head to wiseapp.com for a free transfer.'),
    ('Kachava', 'Go to cachava.com for a free shaker.'),
    ('Kachava', 'Go to trycachava.com for a free shaker.'),
    ('Ventionteams', 'Visit ventionteams.com today.'),
    ('Vercel', 'Deploy at vercell.com today.'),
    ('Lendo', 'Samla dina lån till ett på Lendo.se, Sveriges största jämförelsetjänst.'),
    ('IKEA', 'Upptäck dem i ditt Ikea-varuhus eller på Ikea.se.'),
    ('PwC', 'Utforska ditt nästa steg på pwc.se.'),
    ('Lendo', 'Gå in på lendo.se/lan idag.'),
])
def test_text_ties_the_name_to_a_brand(name, text):
    assert has_brand_evidence(name, text) is True


@pytest.mark.parametrize('name,text', [
    ('Day', 'Free 365 day returns, and 365 day returns on everything.'),
    ('Wise', 'The wise women in your life. Wise words from the wise.'),
    ('Wise', 'Visit acme.com for details.'),
    ('Wise', 'Use code ACME at checkout.'),
    ('Wise', 'Wise is great. We love wise.'),
    ('Wise', 'It was a wise day. Com is short for company.'),
    ('Day', 'Visit today.com for the news.'),
    ('Day', 'Visit holidaydeals.com for savings.'),
    ('Wise', 'Visit otherwise.com for the news.'),
    ('Lendo', 'Lendo jämför lån. Kan du se det? Läs mer på klarna.se.'),
    ('Kachava', 'Go to cadillac.com for a test drive.'),
    ('Wise', ''),
    ('', 'Visit wise.com'),
])
def test_nothing_else_counts(name, text):
    assert has_brand_evidence(name, text) is False


def test_alias_in_the_domain_counts():
    assert has_brand_evidence('Wise Transfers', 'Send money at wise.com today.', aliases=['Wise']) is True


def test_alias_does_not_count_without_a_domain():
    assert has_brand_evidence('Wise Transfers', 'The wise women choose wise gear.', aliases=['Wise']) is False


def test_known_misspelling_variant_counts_for_a_new_label():
    assert has_brand_evidence('Woop', 'Track recovery at whoop.com today.') is True


def test_a_name_written_as_a_domain_is_evidenced_by_its_label():
    assert has_brand_evidence('forhers.com', 'Visit forhers.com today.', aliases=['Hers']) is True


@pytest.mark.parametrize('name,text', [
    ('IKEA', 'Upptäck dem i ditt Ikea-varuhus eller på Ikea.se.'),
    ('PwC', 'Utforska ditt nästa steg på pwc.se.'),
    ('Lendo', 'Gå in på www.lendo.se idag.'),
    ('IKEA', 'Handla på shop.ikea.se idag.'),
    ('PwC', 'Mejla info@pwc.se.'),
    ('Lendo', 'Gå in på https://lendo.se/lan idag.'),
    ('Lendo', 'Jämför lån (lendo.se) idag.'),
    ('Lendo', 'Gå in på "lendo.se" idag.'),
])
def test_own_domain_names_the_brand_exactly(name, text):
    assert has_own_domain(name, text) is True


@pytest.mark.parametrize('name,text', [
    ('Hello', 'Go to hellofresh.com today.'),
    ('Paid', 'Go to getpaid.com today.'),
    ('Paid', 'Use code PAID at checkout.'),
    ('Music', 'Go to amazon-music.com today.'),
    ('Hello', 'Join us at hello.community today.'),
    ('Dream', 'Sign up at dreamteams today.'),
    ('Kring', 'Läs mer på bilförsäkring.se idag.'),
    ('Kring', unicodedata.normalize('NFD', 'Läs mer på bilförsäkring.se idag.')),
    ('Music', 'Go to amazon\u2013music.com today.'),
    ('Music', 'Go to amazon_music.com today.'),
    ('Spoon', 'Go to magic spoon dot com today.'),
    ('Lendo', 'Gå in på lendo dot se idag.'),
    ('Lendo', 'Lendo jämför lån. Läs mer på klarna.se.'),
    ('Lendo', ''),
])
def test_own_domain_needs_the_exact_label(name, text):
    assert has_own_domain(name, text) is False
