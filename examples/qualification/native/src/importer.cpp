import almond.qualification;

int main(int argc, char**)
{
	return almond_qual_value() == (argc == 1 ? 42 : 43) ? 0 : 1;
}
