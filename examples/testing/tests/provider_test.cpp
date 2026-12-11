#include <array>
#include <gmock/gmock.h>
#include <gtest/gtest.h>

namespace
{

	using Axis = std::array<double, 2>;

	class AxisProvider
	{
	public:
		virtual ~AxisProvider() = default;
		virtual Axis read_axis() const = 0;
	};

	Axis acquire_axis(const AxisProvider& provider)
	{
		return provider.read_axis();
	}

	class MockAxisProvider : public AxisProvider
	{
	public:
		MOCK_METHOD(Axis, read_axis, (), (const, override));
	};

	TEST(AxisProviderContract, ReadsExternalAxisOnce)
	{
		testing::StrictMock<MockAxisProvider> provider;
		constexpr Axis axis{4.0, 3.0};
		EXPECT_CALL(provider, read_axis()).WillOnce(testing::Return(axis));
		EXPECT_EQ(acquire_axis(provider), axis);
	}

} // namespace
