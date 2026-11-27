// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

interface IERC20 {
    function transfer(address to, uint256 v) external returns (bool);
    function transferFrom(address from, address to, uint256 v) external returns (bool);
    function balanceOf(address a) external view returns (uint256);
}

/// Tiny constant-product (x*y=k) BNB<->token pool, 0.25% fee.
/// Owner can `rug()` (drain all reserves) — this is what makes
/// Wallet A actually lose in step 4. TESTNET ONLY.
contract MiniPool {
    IERC20 public immutable token;
    address public owner;
    uint256 public reserveBNB;
    uint256 public reserveTok;
    bool private locked;

    event Buy(address indexed who, uint256 bnbIn, uint256 tokOut);
    event Sell(address indexed who, uint256 tokIn, uint256 bnbOut);
    event Rug(uint256 bnb, uint256 tok);

    modifier lock() {
        require(!locked, "reentrant");
        locked = true;
        _;
        locked = false;
    }

    constructor(address _token) {
        token = IERC20(_token);
        owner = msg.sender;
    }

    /// Owner seeds the pool: send BNB as msg.value, and have already
    /// approved `tokAmount` of token to this contract.
    function seed(uint256 tokAmount) external payable lock {
        require(msg.sender == owner, "owner");
        require(reserveBNB == 0 && reserveTok == 0, "seeded");
        require(token.transferFrom(msg.sender, address(this), tokAmount), "xfer");
        reserveBNB = msg.value;
        reserveTok = tokAmount;
    }

    function _amountOut(uint256 inAmt, uint256 inRes, uint256 outRes)
        internal pure returns (uint256)
    {
        uint256 inWithFee = inAmt * 9975;          // 0.25% fee
        return (inWithFee * outRes) / (inRes * 10000 + inWithFee);
    }

    /// Spend BNB, receive tokens. Token Transfer(pool->buyer) => buyer accrues `buy`.
    function buy(uint256 minOut) external payable lock returns (uint256 out) {
        require(msg.value > 0, "no bnb");
        out = _amountOut(msg.value, reserveBNB, reserveTok);
        require(out >= minOut && out < reserveTok, "slippage");
        reserveBNB += msg.value;
        reserveTok -= out;
        require(token.transfer(msg.sender, out), "xfer");
        emit Buy(msg.sender, msg.value, out);
    }

    /// Sell tokens, receive BNB. Token Transfer(seller->pool) => seller accrues `sell`.
    /// Caller must approve `tokIn` first.
    function sell(uint256 tokIn, uint256 minOut) external lock returns (uint256 out) {
        require(tokIn > 0, "no tok");
        out = _amountOut(tokIn, reserveTok, reserveBNB);
        require(out >= minOut && out < reserveBNB, "slippage");
        require(token.transferFrom(msg.sender, address(this), tokIn), "xfer");
        reserveTok += tokIn;
        reserveBNB -= out;
        (bool ok, ) = msg.sender.call{value: out}("");
        require(ok, "bnb send");
        emit Sell(msg.sender, tokIn, out);
    }

    /// Owner pulls everything — the rugpull.
    function rug() external lock {
        require(msg.sender == owner, "owner");
        uint256 b = reserveBNB;
        uint256 t = reserveTok;
        reserveBNB = 0;
        reserveTok = 0;
        if (t > 0) token.transfer(owner, t);
        if (b > 0) {
            (bool ok, ) = owner.call{value: b}("");
            require(ok, "bnb send");
        }
        emit Rug(b, t);
    }

    function spotPriceBNBperTok() external view returns (uint256) {
        if (reserveTok == 0) return 0;
        return (reserveBNB * 1e18) / reserveTok;
    }
}
