/**
 * QuickNode Streams Filter — four.meme TokenPurchase events for KOL D
 *
 * SETUP:
 *   1. Go to https://dashboard.quicknode.com/streams
 *   2. New Stream → BNB Smart Chain → Mainnet
 *   3. Dataset: "Block with Receipts"
 *   4. Customize payload → Write your own filter → paste this code
 *   5. Set destination: Webhook → your public URL (e.g., https://xyz.ngrok.io/webhook)
 *   6. Save the Security Token shown in settings → put in config.yaml
 */
function main(payload) {
  const { data, metadata } = payload;

  // ══════════════════════════════════════════════════════════
  //  CONFIGURE: Set your target wallet here
  // ══════════════════════════════════════════════════════════
  const TARGET_WALLET = "0x2ce9d43d1cba6ae31d7f07bfe0098dfa2d833373"; // KOL D
  const TARGET_CONTRACT = "0x5c952063c7fc8610FFDB798152D69F0B9550762b"; // four.meme TokenManager2
  const TOKEN_PURCHASE_SIG = "0x7db52723a3b2cdd6164364b3b766e65e540d7be48ffa89582956d8eaebe62942";

  const normalizedContract = TARGET_CONTRACT.toLowerCase();
  const normalizedWallet = TARGET_WALLET.toLowerCase();

  const copyTrades = [];

  function extractAddress(dataHex, offset) {
    const d = dataHex.slice(2);
    const start = offset * 64 + 24;
    return "0x" + d.slice(start, start + 40).toLowerCase();
  }

  function extractUint256(dataHex, offset) {
    const d = dataHex.slice(2);
    const start = offset * 64;
    return "0x" + d.slice(start, start + 64);
  }

  function hexToDecimal(hexString) {
    try {
      const hex = hexString.startsWith("0x") ? hexString.slice(2) : hexString;
      return BigInt("0x" + hex).toString();
    } catch (e) {
      return hexString;
    }
  }

  data[0].receipts.forEach((receipt) => {
    const relevantLogs = receipt.logs.filter((log) => {
      if (
        !log.address ||
        log.address.toLowerCase() !== normalizedContract ||
        !log.topics ||
        log.topics[0] !== TOKEN_PURCHASE_SIG ||
        !log.data
      ) {
        return false;
      }
      try {
        const buyerAddress = extractAddress(log.data, 1);
        return buyerAddress === normalizedWallet;
      } catch (e) {
        return false;
      }
    });

    if (relevantLogs.length > 0) {
      const decodedLogs = relevantLogs.map((log) => {
        try {
          return {
            token: extractAddress(log.data, 0),
            buyer: extractAddress(log.data, 1),
            price: hexToDecimal(extractUint256(log.data, 2)),
            amount: hexToDecimal(extractUint256(log.data, 3)),
            cost: hexToDecimal(extractUint256(log.data, 4)),
            fee: hexToDecimal(extractUint256(log.data, 5)),
            offers: hexToDecimal(extractUint256(log.data, 6)),
            funds: hexToDecimal(extractUint256(log.data, 7)),
          };
        } catch (e) {
          return { error: "decode_failed", raw: log.data };
        }
      });

      copyTrades.push({
        transactionHash: receipt.transactionHash,
        blockNumber: receipt.blockNumber,
        blockTimestamp: parseInt(data[0].block.timestamp, 16),
        buyer: TARGET_WALLET,
        contract: TARGET_CONTRACT,
        from: receipt.from,
        to: receipt.to,
        logs: decodedLogs,
        status: receipt.status,
      });
    }
  });

  if (copyTrades.length === 0) return null;

  return { trades: copyTrades };
}
