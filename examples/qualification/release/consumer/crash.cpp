#include <almond/release_fixture.hpp>
#include <base/files/file_path.h>
#include <client/crash_report_database.h>
#include <client/crashpad_client.h>
#include <client/settings.h>
#include <cstdio>

int wmain(int argc, wchar_t** argv)
{
	if (argc != 3)
	{
		std::fputs("Expected the Crashpad handler and database paths.\n", stderr);
		return 2;
	}
	const base::FilePath handler(argv[1]);
	const base::FilePath database_path(argv[2]);
	auto database = crashpad::CrashReportDatabase::Initialize(database_path);
	if (!database || !database->GetSettings()->SetUploadsEnabled(false))
	{
		std::fputs("The local Crashpad database could not be initialized.\n", stderr);
		return 3;
	}
	crashpad::CrashpadClient client;
	if (!client.StartHandler(handler, database_path, base::FilePath(), {}, {},
	                         {{"release", "almond-qual-release-0.1.0"}}, {}, false, false))
	{
		std::fputs("The local Crashpad handler failed to start.\n", stderr);
		return 4;
	}
	almond::release_fixture::qualification_crash();
	return 5;
}
